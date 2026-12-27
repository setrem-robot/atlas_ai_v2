"""Quantidades: "quantos meses tem um ano" responde pela tabela, sem o modelo.

O modelo do robo confunde numero que e fato fechado: medido no Pi, o ano teve
quatro meses e o sistema solar, sete planetas. A pergunta tem sempre a mesma
forma ("quantos X tem Y"), entao da para responder com certeza.

So entra aqui o que nao muda nem depende de opiniao. Medidas se convertem em
qualquer quantidade ("quantos minutos tem tres horas"); o resto e lista. O que
nao estiver nela fica com o modelo.
"""

from __future__ import annotations

import re

from roboteye.core.contas import numero
from roboteye.core.humor import simplificar
from roboteye.core.numbersPt import spell

#: Unidades que se convertem entre si: quanto cada uma vale na menor da familia.
#: Mes e ano ficam a parte dos dias porque a conta nao fecha (28 a 31, 365 ou 366).
_FAMILIAS: tuple[dict[str, int], ...] = (
    {"segundo": 1, "minuto": 60, "hora": 3600, "dia": 86400, "semana": 604800},
    {
        "mes": 1,
        "bimestre": 2,
        "trimestre": 3,
        "semestre": 6,
        "ano": 12,
        "decada": 120,
        "seculo": 1200,
        "milenio": 12000,
    },
    {"milimetro": 1, "centimetro": 10, "metro": 1000, "quilometro": 1_000_000},
    {"grama": 1, "quilo": 1000, "tonelada": 1_000_000},
    {"mililitro": 1, "litro": 1000},
    {"bit": 1, "byte": 8},
    {"byte": 1, "quilobyte": 1024, "megabyte": 1024**2, "gigabyte": 1024**3, "terabyte": 1024**4},
)
_FEMININAS = {"hora", "semana", "decada", "tonelada"}
#: Como se escreve, para a voz e a legenda; as outras nao levam acento.
_ESCRITA = {
    "mes": ("mês", "meses"),
    "decada": ("década", "décadas"),
    "seculo": ("século", "séculos"),
    "milenio": ("milênio", "milênios"),
    "milimetro": ("milímetro", "milímetros"),
    "centimetro": ("centímetro", "centímetros"),
    "quilometro": ("quilômetro", "quilômetros"),
}
_OUTROS_NOMES = {
    "kilobyte": "quilobyte",
    "kilometro": "quilometro",
    "quilograma": "quilo",
    "kilo": "quilo",
}

_POLIGONOS = {
    "triangulo": (3, "triângulo"),
    "quadrado": (4, "quadrado"),
    "retangulo": (4, "retângulo"),
    "losango": (4, "losango"),
    "trapezio": (4, "trapézio"),
    "pentagono": (5, "pentágono"),
    "hexagono": (6, "hexágono"),
    "heptagono": (7, "heptágono"),
    "octogono": (8, "octógono"),
    "eneagono": (9, "eneágono"),
    "decagono": (10, "decágono"),
    "dodecagono": (12, "dodecágono"),
}
_PARTES = {"lados": "lados", "angulos": "ângulos", "vertices": "vértices", "pontas": "pontas"}

#: (o que se conta, onde): a resposta. "" em "onde" e a pergunta sem lugar
#: ("quantos continentes existem"). Alternativas separadas por "|".
_FATOS = {
    ("dias", "ano"): "Um ano tem trezentos e sessenta e cinco dias, e o bissexto, um a mais.",
    ("dias", "ano bissexto"): "Um ano bissexto tem trezentos e sessenta e seis dias.",
    ("dias", "mes"): "Trinta ou trinta e um. Só fevereiro tem vinte e oito, ou vinte e nove.",
    ("dias", "fevereiro|mes de fevereiro"): "Vinte e oito, e vinte e nove em ano bissexto.",
    ("semanas", "ano"): "Um ano tem cinquenta e duas semanas, e sobra um dia.",
    ("semanas", "mes"): "Um mês tem quatro semanas e, quase sempre, mais uns dias.",
    ("estacoes", "ano"): "O ano tem quatro estações: primavera, verão, outono e inverno.",
    ("planetas", "sistema solar"): "O sistema solar tem oito planetas.",
    ("luas", "terra|planeta terra"): "A Terra tem uma lua só.",
    ("continentes", "|mundo|terra|planeta"): (
        "São seis, contando a América como um só. Quem separa a do Norte da do Sul conta sete."
    ),
    ("oceanos", "|mundo|terra|planeta"): (
        "São cinco: Atlântico, Pacífico, Índico, Ártico e Antártico."
    ),
    ("estados", "brasil"): "O Brasil tem vinte e seis estados e o Distrito Federal.",
    (
        "regioes",
        "brasil",
    ): "O Brasil tem cinco regiões: Norte, Nordeste, Centro-Oeste, Sudeste e Sul.",
    ("estados", "estados unidos|eua"): "Os Estados Unidos têm cinquenta estados.",
    ("estrelas", "bandeira do brasil|bandeira brasileira"): (
        "A bandeira do Brasil tem vinte e sete estrelas."
    ),
    ("letras", "alfabeto|nosso alfabeto|alfabeto portugues"): "O alfabeto tem vinte e seis letras.",
    ("cores", "arco iris"): "O arco-íris tem sete cores.",
    ("sentidos", "ser humano|corpo humano|gente"): (
        "São cinco: visão, audição, olfato, paladar e tato."
    ),
    ("ossos", "corpo humano|ser humano|adulto|corpo"): (
        "Um adulto tem duzentos e seis ossos. O bebê nasce com mais, e alguns se juntam."
    ),
    ("dentes", "adulto|ser humano|pessoa|pessoa adulta|boca"): (
        "Um adulto tem trinta e dois dentes, contando os do siso."
    ),
    ("dedos", "mao"): "A mão tem cinco dedos.",
    ("cromossomos", "ser humano|celula humana|corpo humano"): (
        "O ser humano tem quarenta e seis cromossomos, em vinte e três pares."
    ),
    ("pernas|patas", "aranha"): "A aranha tem oito pernas.",
    (
        "pernas|patas",
        "inseto|formiga|abelha|mosca|barata|borboleta",
    ): "Tem seis: todo inseto é assim.",
    ("bracos|tentaculos", "polvo"): "O polvo tem oito braços.",
    ("coracoes", "polvo"): "O polvo tem três corações.",
    ("jogadores", "time de futebol|futebol|time de futebol de campo"): (
        "Um time de futebol tem onze jogadores em campo."
    ),
    ("jogadores", "time de volei|volei"): "Um time de vôlei tem seis jogadores em quadra.",
    (
        "jogadores",
        "time de basquete|basquete",
    ): "Um time de basquete tem cinco jogadores em quadra.",
    ("jogadores", "time de futsal|futsal"): "Um time de futsal tem cinco jogadores, com o goleiro.",
    ("teclas", "piano"): "O piano tem oitenta e oito teclas.",
    ("cordas", "violao"): "O violão tem seis cordas.",
    ("notas|notas musicais", "|musica|escala"): "São sete: dó, ré, mi, fá, sol, lá e si.",
    ("graus", "circulo|circunferencia|volta|volta completa"): (
        "Uma volta completa tem trezentos e sessenta graus."
    ),
    ("faces|lados", "cubo|dado"): "Tem seis faces.",
    ("arestas", "cubo"): "O cubo tem doze arestas.",
    ("vertices", "cubo"): "O cubo tem oito vértices.",
}
_TABELA = {
    (coisa, onde): resposta
    for (coisas, ondes), resposta in _FATOS.items()
    for coisa in coisas.split("|")
    for onde in ondes.split("|")
}

_PERGUNTA = re.compile(
    r"^(?:atlas )?(?:e )?(?:(?:me )?(?:diz|fala) |(?:voce )?sabe )?"
    r"quant[ao]s (?P<coisa>\w+(?: musicais)?)"
    r" (?:que )?(?:tem|ha|existem?|sao|possui|cabem|fazem|formam)(?: ao todo)?(?P<onde>(?: \w+)*)$"
)
_QUANTO_VALE = re.compile(r"^(?:atlas )?quanto (?:vale|e|tem) um (?P<onde>\w+byte)$")
#: So o artigo e a preposicao da frente; "uma" e "um" tambem contam um.
_ARTIGO = re.compile(r"^(?:(?:em|no|na|num|numa|o|a|os|as|cada|todo|toda|do|da|um|uma) )+")


def _singular(palavra: str) -> str:
    base = "mes" if palavra in ("mes", "meses") else palavra.removesuffix("s")
    return _OUTROS_NOMES.get(base, base)


def _medida(quantos: int, unidade: str) -> str:
    um, varios = _ESCRITA.get(unidade, (unidade, unidade + "s"))
    return f"{spell(quantos, feminine=unidade in _FEMININAS)} {um if quantos == 1 else varios}"


def _converter(coisa: str, onde: str) -> str | None:
    """ "quantos minutos tem tres horas": so quando a conta da um numero inteiro."""
    *conta, unidade = onde.split()
    quantos = 1 if conta in ([], ["um"], ["uma"]) else numero(" ".join(conta))
    menor, maior = _singular(coisa), _singular(unidade)
    if quantos is None or not 0 < quantos <= 1000 or menor == maior:
        return None
    for familia in _FAMILIAS:
        if menor in familia and maior in familia:
            total, resto = divmod(quantos * familia[maior], familia[menor])
            if resto or total == 0:
                return None
            frase = f"{_medida(quantos, maior)} {'tem' if quantos == 1 else 'têm'}"
            return f"{frase[0].upper()}{frase[1:]} {_medida(total, menor)}."
    return None


def responder(pergunta: str) -> str | None:
    """Resposta pronta se a frase inteira perguntar uma quantidade conhecida."""
    s = simplificar(pergunta)
    if m := _QUANTO_VALE.match(s):
        maior = _singular(m["onde"])
        anterior = {"quilobyte": "bytes", "megabyte": "quilobytes", "gigabyte": "megabytes"}
        return _converter(anterior.get(maior, "gigabytes"), maior)
    m = _PERGUNTA.match(s)
    if m is None:
        return None
    coisa, onde = m["coisa"], m["onde"].strip()
    lugar = _ARTIGO.sub("", onde + " ").strip()
    if resposta := _TABELA.get((coisa, lugar)):
        return resposta
    if coisa in _PARTES and lugar in _POLIGONOS:
        lados, nome = _POLIGONOS[lugar]
        return f"O {nome} tem {spell(lados)} {_PARTES[coisa]}."
    return _converter(coisa, lugar) if lugar else None
