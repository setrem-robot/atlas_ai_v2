"""Reescreve um texto para que a sintese o leia como gente.

O modelo de linguagem escreve para ser lido com os olhos: "R$ 25,90", "15:30",
"23°C". O modelo de voz nunca viu isso escrito assim em quantidade suficiente e
soletra, erra ou pula. Este modulo faz a ponte, trocando cada forma abreviada
pelo que uma pessoa diria em voz alta.

**A ordem das trocas importa.** "R$ 25,90" tem um numero decimal dentro; se a
regra dos decimais rodar antes da regra do dinheiro, sobra "vinte e cinco
virgula noventa reais", que ninguem fala. As regras mais especificas vem
primeiro, e cada uma consome o que reconheceu.

**Conservador de proposito.** Cada troca aqui e uma chance de estragar um texto
que estava certo — um "m" virando "metros" no meio de uma sigla, um "1.234" que
era numero de versao virando "mil duzentos e trinta e quatro". Quando uma forma
e ambigua, este modulo prefere nao mexer: a voz lendo um simbolo estranho de vez
em quando incomoda menos que uma frase remontada errado.
"""

from __future__ import annotations

import re

from roboteye.core.numbersPt import spell, spellDecimal, spellOrdinal

#: Abreviacoes que aparecem em conversa e que a sintese leria letra por letra.
ABBREVIATIONS = {
    "dr": "doutor",
    "dra": "doutora",
    "sr": "senhor",
    "sra": "senhora",
    "srta": "senhorita",
    "prof": "professor",
    "profa": "professora",
    "etc": "et cetera",
    "obs": "observação",
    "pag": "página",
    "tel": "telefone",
}

#: Palavras que a voz pronuncia errado, reescritas como se falam.
#:
#: O Piper le pelas regras do espeak, e para elas "SETREM" e paroxitona: saia
#: "SE-trem", com o primeiro "e" aberto. Quem e de la diz "se-TREM" — e o acento
#: escrito e o unico jeito de dizer isso ao espeak. A troca vale so para a voz:
#: a legenda na tela continua com a grafia de verdade.
PRONUNCIATIONS = {
    "setrem": "Setrém",
}

#: Unidades seguras de expandir: nao colidem com palavras comuns nem com siglas.
UNITS = {
    "km/h": ("quilômetro por hora", "quilômetros por hora"),
    "km": ("quilômetro", "quilômetros"),
    "kg": ("quilo", "quilos"),
    "cm": ("centímetro", "centímetros"),
    "mm": ("milímetro", "milímetros"),
    "ml": ("mililitro", "mililitros"),
    "gb": ("giga", "gigas"),
    "mb": ("mega", "megas"),
}


def normalize(text: str) -> str:
    """Aplica todas as trocas, da forma mais especifica para a mais geral."""
    for rule in _RULES:
        text = rule(text)
    return text


# ---------------------------------------------------------------------------
# Regras, na ordem em que rodam
# ---------------------------------------------------------------------------
def money(text: str) -> str:
    """`R$ 25,90` -> "vinte e cinco reais e noventa centavos"."""

    def replace(match: re.Match[str]) -> str:
        if scale := match.group("scale"):  # "R$ 2,5 milhões", "R$ 5 mil"
            cents = match.group("cents")
            number = spellNumber(match.group("whole") + (f",{cents}" if cents else ""))
            return f"{number} {scale} {'reais' if scale.lower() == 'mil' else 'de reais'}"
        whole = toInt(match.group("whole"))
        cents = int((match.group("cents") or "0").ljust(2, "0")[:2])

        reais = f"{spell(whole)} {'real' if whole == 1 else 'reais'}"
        if cents == 0:
            return reais
        centavos = f"{spell(cents)} {'centavo' if cents == 1 else 'centavos'}"
        return f"{reais} e {centavos}"

    return _MONEY.sub(replace, text)


def percent(text: str) -> str:
    """`35%` -> "trinta e cinco por cento"."""

    def replace(match: re.Match[str]) -> str:
        return f"{spellNumber(match.group('number'))} por cento"

    return _PERCENT.sub(replace, text)


def time(text: str) -> str:
    """`15:30` -> "quinze e trinta"; `15:00` e `15h` -> "quinze horas"."""

    def replace(match: re.Match[str]) -> str:
        hour = int(match.group("hour") or match.group("alone"))
        minute = int(match.group("minute") or match.group("minuteH") or 0)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return match.group(0)

        # "hora" e feminino: uma hora, vinte e uma horas. Os minutos nao seguem
        # a hora — dizem-se no masculino.
        spoken = spell(hour, feminine=True)
        if minute == 0:
            return f"{spoken} {'hora' if hour == 1 else 'horas'}"
        return f"{spoken} e {spell(minute)}"

    return _TIME.sub(replace, text)


def temperature(text: str) -> str:
    """`23°C` -> "vinte e tres graus"."""

    def replace(match: re.Match[str]) -> str:
        number = spellNumber(match.group("number"))
        return f"{number} {'grau' if match.group('number') == '1' else 'graus'}"

    return _TEMPERATURE.sub(replace, text)


def units(text: str) -> str:
    """`5 km` -> "cinco quilômetros"."""

    def replace(match: re.Match[str]) -> str:
        raw = match.group("number")
        unit = match.group("unit").lower()
        singular, plural = UNITS[unit]
        name = singular if raw in {"1", "-1"} else plural
        return f"{spellNumber(raw)} {name}"

    return _UNIT.sub(replace, text)


def ordinals(text: str) -> str:
    """`1º` -> "primeiro"; `2ª` -> "segunda"."""

    def replace(match: re.Match[str]) -> str:
        marker = match.group("marker") or match.group("letter").lower()
        return spellOrdinal(int(match.group("number")), feminine=marker in "ªa")

    return _ORDINAL.sub(replace, text)


def abbreviations(text: str) -> str:
    """`Dr.` -> "doutor"."""

    def replace(match: re.Match[str]) -> str:
        return ABBREVIATIONS[match.group(1).lower()]

    return _ABBREV.sub(replace, text)


def pronunciations(text: str) -> str:
    """`SETREM` -> "Setrém" (ver `PRONUNCIATIONS`)."""

    def replace(match: re.Match[str]) -> str:
        return PRONUNCIATIONS[match.group(1).lower()]

    return _PRONUNCIATION.sub(replace, text)


def dottedDecimal(text: str) -> str:
    """`3.5` -> "três ponto cinco", que serve para medida e para versao.

    `1.234` e milhar e `1.2.3` nao e um numero so: ficam para as outras regras.
    """

    def replace(match: re.Match[str]) -> str:
        whole, fraction = match.groups()
        return spellDecimal(int(whole), fraction).replace("vírgula", "ponto")

    return _DOTTED.sub(replace, text)


def numbers(text: str) -> str:
    """O que sobrou de numero solto, incluindo decimais e milhar com ponto."""
    return _NUMBER.sub(lambda m: spellNumber(m.group(0)), text)


# ---------------------------------------------------------------------------
# Apoio
# ---------------------------------------------------------------------------
def toInt(raw: str) -> int:
    """Le um inteiro que pode vir com ponto de milhar."""
    return int(raw.replace(".", ""))


def spellNumber(raw: str) -> str:
    """Escreve por extenso um numero cru, com ou sem parte decimal."""
    raw = raw.strip()
    negative = raw.startswith("-")
    raw = raw.lstrip("+-")

    whole, _, fraction = raw.partition(",")
    try:
        value = toInt(whole or "0")
    except ValueError:
        return raw

    text = spellDecimal(value, fraction) if fraction else spell(value)
    return f"menos {text}" if negative else text


# Um numero como aparece escrito: milhar com ponto, decimal com virgula.
_RAW = r"\d{1,3}(?:\.\d{3})+|\d+"

_MONEY = re.compile(
    rf"R\$\s*(?P<whole>{_RAW})(?:,(?P<cents>\d{{1,2}}))?"
    r"(?:\s+(?P<scale>mil|milh(?:ão|ões)|bilh(?:ão|ões))\b)?",
    re.IGNORECASE,
)
_PERCENT = re.compile(rf"(?P<number>-?(?:{_RAW})(?:,\d+)?)\s*%")
_TIME = re.compile(
    r"\b(?:(?P<hour>\d{1,2})(?::(?P<minute>\d{2})h?|h(?P<minuteH>\d{2})(?:min)?)"
    r"|(?P<alone>\d{1,2})h)\b"
)
# So com o "C": "30 graus" a regra dos numeros ja resolve, e "1°" e ordinal.
_TEMPERATURE = re.compile(rf"(?P<number>-?(?:{_RAW})(?:,\d+)?)\s*(?:°\s*|graus?\s+)C\b")


def longestFirst(words: object) -> str:
    """Alternativa de regex com as opcoes maiores na frente.

    A ordem nao e cosmetica: a alternancia do `re` para na primeira opcao que
    casa, entao "km" antes de "km/h" faria "80 km/h" virar "oitenta quilometros
    /h".
    """
    return "|".join(sorted(words, key=len, reverse=True))  # type: ignore[call-overload]


_UNIT = re.compile(
    rf"(?P<number>-?(?:{_RAW})(?:,\d+)?)\s*(?P<unit>{longestFirst(UNITS)})\b",
    re.IGNORECASE,
)
# "1a" e "1o" so grudados: em "10 a 20 alunos" o "a" e preposicao.
_ORDINAL = re.compile(
    r"\b(?P<number>\d{1,2})(?:\s*(?P<marker>[ºª°])|(?P<letter>[ao]))(?!\w)", re.IGNORECASE
)
_ABBREV = re.compile(rf"\b({longestFirst(ABBREVIATIONS)})\.", re.IGNORECASE)
_PRONUNCIATION = re.compile(rf"\b({longestFirst(PRONUNCIATIONS)})\b", re.IGNORECASE)
_DOTTED = re.compile(r"(?<![\d.,:])(\d+)\.(\d{1,2}|\d{4,})(?![\d:]|[.,]\d)")
# Os dois-pontos ao redor sao um veto: um numero grudado num deles faz parte de
# algo maior — uma hora, um placar, uma duracao. A regra da hora ja teve a sua
# chance e, se recusou, foi porque nao reconheceu o formato. Ler as metades como
# numeros soltos remontaria a expressao errado, que e pior que nao mexer.
_NUMBER = re.compile(rf"(?<![\d:])-?(?:{_RAW})(?:,\d+)?(?![\d:])")

#: A ordem e a propria regra: quem reconhece mais contexto vai primeiro.
_RULES = (
    money,
    time,
    percent,
    temperature,
    units,
    ordinals,
    abbreviations,
    pronunciations,
    dottedDecimal,
    numbers,
)
