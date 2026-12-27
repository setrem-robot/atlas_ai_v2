"""Testes do cumprimento, do obrigado e do tchau respondidos sem o modelo."""

from __future__ import annotations

import pytest

from roboteye.core.cumprimentos import _ATE, _DE_NADA, _OLA, _TURNOS, _VOU_BEM, responder
from roboteye.core.neutroPt import neutralize


@pytest.mark.parametrize(
    ("fala", "esperadas"),
    [
        ("oi", _OLA),
        ("Olá, Atlas!", _OLA),
        ("oi oi", _OLA),
        ("e aí", _OLA),
        ("bom dia", _TURNOS["bom dia"]),
        ("Oi Atlas, boa tarde", _TURNOS["boa tarde"]),
        ("boa noite atlas", _TURNOS["boa noite"]),
        ("tudo bem", _VOU_BEM),
        ("oi tudo bem com você", _VOU_BEM),
        ("como você está", _VOU_BEM),
        ("como vai você", _VOU_BEM),
        ("obrigado", _DE_NADA),
        ("muito obrigada pela ajuda", _DE_NADA),
        ("tá bom, valeu", _DE_NADA),
        ("tchau", _ATE),
        ("falou tchau", _ATE),
        ("até amanhã atlas", _ATE),
    ],
)
def testRespondeNaHora(fala: str, esperadas: tuple[str, ...]) -> None:
    assert responder(fala) in esperadas


def testBomDiaComPerguntaRespondeOsDois() -> None:
    assert responder("bom dia tudo bem").startswith("Bom dia! ")


@pytest.mark.parametrize(
    "fala",
    [
        "",
        "atlas",
        "oi quantos alunos tem o curso",
        "bom dia que horas são",
        "bom dia em inglês",
        "tudo bem se eu perguntar uma coisa",
        "como vai ser a prova",
        "como está o tempo",
        "o que significa obrigado",
        "obrigado por nada",
        "sou obrigado a votar",
        "até logo em espanhol",
        "tá bom",
        "sim",
        "não obrigado quero outra resposta",
    ],
)
def testOResto(fala: str) -> None:
    assert responder(fala) is None


def testNenhumaRespostaMarcaGenero() -> None:
    for fala in (*_OLA, *_VOU_BEM, *_DE_NADA, *_ATE, *sum(_TURNOS.values(), ())):
        assert neutralize(fala) == fala
