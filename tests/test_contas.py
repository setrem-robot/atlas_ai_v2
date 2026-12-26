"""Contas: ela calcula as perguntas de aritmetica sem passar pelo modelo."""

from __future__ import annotations

import pytest

from roboteye.core.contas import numero, responder
from roboteye.core.numbersPt import spell
from roboteye.core.text import simplificar


@pytest.mark.parametrize(
    ("texto", "valor"),
    [
        ("dezesseis", 16),
        ("cento e vinte e tres", 123),
        ("dois mil e vinte e seis", 2026),
        ("mil", 1000),
        ("42", 42),
        ("o pao", None),
        ("cento e vinte mil trezentos e quatro", 120304),
        ("mil duzentos e trinta", 1230),
        # Dois numeros seguidos nao sao a soma deles.
        ("dois e quatro", None),
        ("vinte trinta", None),
        ("oito cinquenta e seis", None),
        ("cem e dois", None),
        ("vinte e", None),
    ],
)
def test_numero_por_extenso(texto: str, valor: int | None) -> None:
    assert numero(texto) == valor


@pytest.mark.parametrize(
    ("pergunta", "resultado"),
    [
        ("quanto é doze vezes três", "36"),
        ("qual a raiz quadrada de dezesseis", "4"),
        ("um mais sete", "8"),
        ("quanto dá cem dividido por oito", "12,5"),
        ("quanto é dois menos cinco", "menos 3"),
        ("Atlas, quanto é nove ao quadrado?", "81"),
        ("raiz quadrada de dois", "mais ou menos 1,4"),
    ],
)
def test_conta_certa(pergunta: str, resultado: str) -> None:
    resposta = responder(pergunta)
    assert resposta is not None
    assert resposta.rstrip(".").endswith(resultado)


@pytest.mark.parametrize(
    "pergunta",
    [
        "o que é um while",
        "quanto é dois mais dois em binário",
        "eu quero mais tempo",
        "quantos anos tem a setrem",
        "me conta uma piada",
        # O resultado dito junto entrava na conta: 2 + 6, 7 x 64.
        "dois mais dois é quatro",
        "sete vezes oito é cinquenta e seis?",
        "vinte mais vinte é cinco",
        "dois mais dois e quatro",
    ],
)
def test_nao_e_conta(pergunta: str) -> None:
    assert responder(pergunta) is None


def test_le_todo_numero_que_ela_escreve() -> None:
    for valor in [*range(1100), *range(1100, 1_000_000, 397)]:
        assert numero(simplificar(spell(valor))) == valor


def test_decimal_exato_nao_e_aproximado() -> None:
    assert "mais ou menos" not in (responder("quanto é cem dividido por oito") or "mais ou menos")


def test_divisao_por_zero() -> None:
    assert "zero" in (responder("quanto é cinco dividido por zero") or "")


@pytest.mark.parametrize(
    ("pergunta", "resultado"),
    [
        ("quanto é a metade de cem", "50"),
        ("metade de sete", "3,5"),
        ("quanto é o dobro de quinze", "30"),
        ("qual o triplo de vinte e um", "63"),
        ("quanto é dez por cento de duzentos", "20"),
        ("quanto é 5% de 2500", "125"),
        ("quanto é um dividido por mil", "0,001"),
        ("5 mais -3", "2"),
        ("-5 menos -3", "menos 2"),
        ("quanto é um dividido por três mil", "mais ou menos 0,0003"),
    ],
)
def test_metade_dobro_e_porcentagem(pergunta: str, resultado: str) -> None:
    resposta = responder(pergunta)
    assert resposta is not None
    assert resposta.rstrip(".").endswith(f" {resultado}"), resposta


@pytest.mark.parametrize(
    "pergunta",
    [
        "quanto é " + "9" * 400 + " dividido por 3",  # estourava o float
        "quanto é 999999999 ao cubo",  # a voz nao tem nome para isto
        "metade de mim quer ir",
        "raiz quadrada de -9",  # respondia 3
        "2² mais 3",  # levantava ValueError
        "como calcular 10 por cento de 200",
    ],
)
def test_conta_que_fica_com_o_modelo(pergunta: str) -> None:
    assert responder(pergunta) is None
