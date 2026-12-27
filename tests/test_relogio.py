"""Hora e data pelo relogio do robo."""

from __future__ import annotations

from datetime import datetime

import pytest

from roboteye.core.normalizePt import normalize
from roboteye.core.relogio import responder

SABADO = datetime(2026, 12, 26, 15, 20)


@pytest.mark.parametrize(
    ("pergunta", "resposta"),
    [
        ("que horas são", "São 15:20."),
        ("atlas me diz que horas são agora", "São 15:20."),
        ("você sabe que horas são", "São 15:20."),
        ("horas", "São 15:20."),
        ("que dia é hoje", "Hoje é sábado, 26 de dezembro de 2026."),
        ("hoje é que dia", "Hoje é sábado, 26 de dezembro de 2026."),
        ("qual é a data de hoje", "Hoje é sábado, 26 de dezembro de 2026."),
        ("que dia da semana é hoje", "Hoje é sábado."),
        ("que dia é amanhã", "Amanhã é domingo, 27 de dezembro."),
        ("em que mês estamos", "Estamos em dezembro."),
        ("estamos em que ano", "Estamos em 2026."),
    ],
)
def test_responde_pelo_relogio(pergunta: str, resposta: str) -> None:
    assert responder(pergunta, SABADO) == resposta


@pytest.mark.parametrize(
    ("hora", "falada"),
    [
        ((0, 0), "É meia-noite."),
        ((0, 5), "É meia-noite e cinco."),
        ((1, 0), "É uma hora."),
        ((1, 5), "É uma e cinco."),
        ((12, 0), "É meio-dia."),
        ((14, 0), "São quatorze horas."),
        ((21, 30), "São vinte e uma e trinta."),
    ],
)
def test_hora_falada(hora: tuple[int, int], falada: str) -> None:
    resposta = responder("que horas são", datetime(2026, 12, 26, *hora))
    assert resposta is not None and normalize(resposta) == falada


def test_primeiro_do_mes_na_virada_do_ano() -> None:
    resposta = responder("que dia é amanhã", datetime(2026, 12, 31, 9, 0))
    assert resposta is not None
    assert normalize(resposta) == "Amanhã é sexta-feira, primeiro de janeiro."


@pytest.mark.parametrize(
    "pergunta",
    [
        "que horas abre a biblioteca",
        "que horas são no japão",
        "em que ano foi criada a setrem",
        "que dia é a prova",
        "quantas horas tem um dia",
    ],
)
def test_outra_pergunta_fica_com_o_modelo(pergunta: str) -> None:
    assert responder(pergunta, SABADO) is None
