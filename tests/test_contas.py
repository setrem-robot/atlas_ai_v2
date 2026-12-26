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
