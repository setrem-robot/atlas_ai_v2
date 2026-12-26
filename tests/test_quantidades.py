"""Quantidades que ela responde pela tabela, sem o modelo."""

from __future__ import annotations

import pytest

from roboteye.core.neutroPt import neutralize
from roboteye.core.quantidades import _FATOS, responder


@pytest.mark.parametrize(
    ("pergunta", "trecho"),
    [
        ("quantos meses tem um ano", "doze meses"),
        ("atlas quantas horas tem em um dia", "vinte e quatro horas"),
        ("quantos minutos tem duas horas", "Duas horas têm cento e vinte minutos"),
        ("quantos segundos tem uma hora", "três mil e seiscentos segundos"),
        ("quantos anos tem em uma década", "dez anos"),
        ("quantos anos há num século", "cem anos"),
        ("quantos centímetros tem um metro?", "cem centímetros"),
        ("quantos gramas tem meio quilo", None),
        ("quantos bits tem um byte", "oito bits"),
        ("quantos megabytes tem um gigabyte", "mil e vinte e quatro megabytes"),
        ("quanto vale um kilobyte", "mil e vinte e quatro bytes"),
        ("quantos lados tem um hexágono", "seis lados"),
        ("quantos planetas tem o sistema solar", "oito"),
        ("quantos planetas tem no sistema solar", "oito"),
        ("quantos continentes existem", "seis"),
        ("quantos estados tem o brasil", "vinte e seis"),
        ("quantos braços tem um polvo", "oito"),
        ("quantos dias tem um ano", "trezentos e sessenta e cinco"),
        ("quantos dias tem o mês de fevereiro", "Vinte e oito"),
        ("me diz quantos dentes tem o ser humano", "trinta e dois"),
    ],
)
def test_quantidade(pergunta: str, trecho: str | None) -> None:
    resposta = responder(pergunta)
    if trecho is None:
        assert resposta is None
    else:
        assert resposta is not None and trecho in resposta


@pytest.mark.parametrize(
    "pergunta",
    [
        "quantos anos tem a setrem",
        "quantos anos tem o brasil",
        "quantos planetas existem",
        "quantos alunos tem o curso",
        "quantos dias tem esse mês",
        "quantos minutos tem um ano",  # a conta depende do bissexto
        "quantos quilos tem um litro",
        "quantas horas tem um minuto",  # nao da inteiro
        "quantos meses tem um ano em marte",
        "o que é um ano",
        "quantos lados tem uma moeda",
    ],
)
def test_o_que_nao_sabe_fica_com_o_modelo(pergunta: str) -> None:
    assert responder(pergunta) is None


def test_respostas_curtas_e_sem_genero() -> None:
    for resposta in _FATOS.values():
        assert len(resposta.split()) <= 20, resposta
        assert neutralize(resposta) == resposta
