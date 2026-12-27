"""Contas: ela calcula de verdade em vez de chutar.

O modelo do robo e pequeno demais para aritmetica. Medido no Pi: "qual a raiz
quadrada de dezesseis" deu "oito"; com mais penalidade de repeticao, "doze
vezes tres" virou "quinhentos". Conta, porem, tem forma — "quanto e doze vezes
tres", "raiz quadrada de dezesseis" — e a forma da para reconhecer sem modelo.

A transcricao do Vosk chega por extenso ("doze vezes tres"), entao os numeros
sao lidos de palavras. A resposta sai com digitos: o locutor ja os escreve por
extenso antes da voz (`core/normalizePt.py`), e a legenda mostra o numero.
So responde quando a frase inteira e uma conta; qualquer coisa a mais ("quanto
e dois mais dois em binario") fica com o modelo.
"""

from __future__ import annotations

import math
import random
import re

from roboteye.core.humor import simplificar

_UNIDADES = {
    "zero": 0,
    "um": 1,
    "uma": 1,
    "dois": 2,
    "duas": 2,
    "tres": 3,
    "quatro": 4,
    "cinco": 5,
    "seis": 6,
    "sete": 7,
    "oito": 8,
    "nove": 9,
    "dez": 10,
    "onze": 11,
    "doze": 12,
    "treze": 13,
    "quatorze": 14,
    "catorze": 14,
    "quinze": 15,
    "dezesseis": 16,
    "dezessete": 17,
    "dezoito": 18,
    "dezenove": 19,
    "vinte": 20,
    "trinta": 30,
    "quarenta": 40,
    "cinquenta": 50,
    "sessenta": 60,
    "setenta": 70,
    "oitenta": 80,
    "noventa": 90,
    "cem": 100,
    "cento": 100,
    "duzentos": 200,
    "duzentas": 200,
    "trezentos": 300,
    "quatrocentos": 400,
    "quinhentos": 500,
    "seiscentos": 600,
    "setecentos": 700,
    "oitocentos": 800,
    "novecentos": 900,
}

_PEDIDO = (
    r"^(?:atlas )?(?:me )?(?:(?:diz|fala|calcula|sabe)(?: pra mim)? )?"
    r"(?:quanto (?:que )?(?:eh?|da|seria|fica)|qual(?: eh?)?(?: o resultado de)?|calcula)?\s*"
)
_OPERACAO = {
    "mais": "+",
    "menos": "-",
    "vezes": "*",
    "x": "*",
    "multiplicado por": "*",
    "dividido por": "/",
    "divido por": "/",
    "sobre": "/",
}
_BINARIA = re.compile(
    _PEDIDO + r"(?P<a>[\w ]+?) (?P<op>mais|menos|vezes|x|multiplicado por|dividido por|divido por"
    r"|sobre) (?P<b>[\w ]+)$"
)
_RAIZ = re.compile(_PEDIDO + r"(?:a )?raiz quadrada de (?P<a>[\w ]+)$")
_PARTE = re.compile(_PEDIDO + r"(?:[ao] )?(?P<parte>metade|dobro|triplo) de (?P<a>[\w ]+)$")
_VEZES_PARTE = {"metade": 0.5, "dobro": 2, "triplo": 3}
_PORCENTO = re.compile(_PEDIDO + r"(?P<a>[\w ]+?) por cento de (?P<b>[\w ]+)$")
_POTENCIA = re.compile(_PEDIDO + r"(?P<a>[\w ]+?) ao (?P<exp>quadrado|cubo)$")


#: Numero digitado maior que isto nao e conta de conversa, e estourava o float.
_MAX_DIGITOS = 9


def numero(texto: str) -> int | None:
    """Le um numero escrito por extenso ou com digitos; None se nao for um numero so.

    As partes tem de vir em ordem, como se fala: "cinquenta e seis" e um numero,
    "dois e quatro" e "vinte trinta" sao dois. Somar qualquer sequencia fazia
    "dois mais dois é quatro" virar 2 + 6.
    """
    palavras = texto.split()
    if len(palavras) == 1 and palavras[0].isdecimal():  # "2²" passa no isdigit e quebra o int
        return int(palavras[0]) if len(palavras[0]) <= _MAX_DIGITOS else None
    total = atual = 0
    #: O proximo valor tem de ser menor que isto: 100 depois da centena, 10
    #: depois da dezena, nada (0) depois de uma unidade.
    teto = 1000
    passouMil = False
    anterior = ""
    for palavra in palavras:
        if palavra == "e":
            if anterior in ("", "e"):
                return None
        elif palavra == "mil":
            if passouMil or anterior == "e":
                return None
            total, atual, teto, passouMil = (atual or 1) * 1000, 0, 1000, True
        elif palavra in _UNIDADES:
            valor = _UNIDADES[palavra]
            if valor >= teto or (valor == 0 and len(palavras) > 1):
                return None
            if atual and anterior != "e":  # "cento vinte": dentro da centena o "e" se fala
                return None
            atual += valor
            # "cento" recebe dezena e "vinte" recebe unidade; "cem" e "doze", nada.
            completa = palavra != "cem" and valor >= 20
            teto = (100 if valor >= 100 else 10) if completa else 0
        else:
            return None
        anterior = palavra
    return None if anterior in ("", "e") else total + atual


def _operando(texto: str) -> int | None:
    """O numero de um lado da conta, que pode ser negativo: "5 mais -3"."""
    valor = numero(texto.removeprefix("menos "))
    return -valor if valor is not None and texto.startswith("menos ") else valor


def _falado(valor: float) -> str:
    """Numero com digitos e virgula decimal, como o locutor sabe ler."""
    if valor == int(valor):
        return str(int(valor))
    return f"{valor:.{_casas(valor)}f}".replace(".", ",").removesuffix(",0")


def _casas(valor: float) -> int:
    """Uma casa ("um virgula quatro" se fala), ou as que faltarem para nao dar zero."""
    casas = 1
    while casas < 9 and round(valor, casas) == 0:
        casas += 1
    return casas


def responder(pergunta: str) -> str | None:
    """Resposta pronta se a pergunta for uma conta; None deixa para o modelo."""
    # "é" e verbo e "e" soma ("vinte e um"); sem acento os dois ficam iguais. O
    # verbo do comeco ("quanto é") o `_PEDIDO` consome; outro adiante quer dizer
    # que a frase nao e so a conta ("dois mais dois é quatro").
    s = re.sub(r"\bé\b", "eh", pergunta.lower()).replace("%", " por cento")
    s = simplificar(re.sub(r"(?<!\w)-(?=\d)", "menos ", s))  # o sinal some na limpeza
    if m := _BINARIA.match(s):
        a, b = _operando(m["a"]), _operando(m["b"])
        if a is None or b is None:
            return None
        op = _OPERACAO[m["op"]]
        if op == "/" and b == 0:
            return "Dividir por zero não dá: nenhum número vezes zero chega lá."
        valor = {"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else 0}[op]
        conta = f"{a} {m['op']} {b}"
    elif m := _RAIZ.match(s):
        a = numero(m["a"])
        if a is None:
            return None
        valor = math.sqrt(a)
        conta = f"A raiz quadrada de {a}"
    elif m := _PARTE.match(s):
        a = numero(m["a"])
        if a is None:
            return None
        valor = a * _VEZES_PARTE[m["parte"]]
        conta = f"{'a' if m['parte'] == 'metade' else 'o'} {m['parte']} de {a}"
    elif m := _PORCENTO.match(s):
        a, b = numero(m["a"]), numero(m["b"])
        if a is None or b is None:
            return None
        valor = a * b / 100
        conta = f"{a}% de {b}"
    elif m := _POTENCIA.match(s):
        a = numero(m["a"])
        if a is None:
            return None
        valor = a ** (2 if m["exp"] == "quadrado" else 3)
        conta = f"{a} ao {m['exp']}"
    else:
        return None
    if abs(valor) >= 10**15:  # a voz so tem nome ate trilhao
        return None
    resultado = _falado(valor)
    if valor < 0:
        resultado = f"menos {_falado(-valor)}"
    if round(valor, _casas(valor)) != valor:  # so o arredondado e "mais ou menos"; 12,5 e exato
        resultado = f"mais ou menos {resultado}"
    conta = conta[0].upper() + conta[1:]
    return random.choice(
        (f"{conta} dá {resultado}.", f"{conta} é {resultado}.", f"Dá {resultado}.")
    )
