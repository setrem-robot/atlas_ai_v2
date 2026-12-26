"""Fala brava sem o modelo e corte do laco em que o modelo pequeno entra."""

from __future__ import annotations

import re

from roboteye.core.braveza import _BRAVA, _MUITO_BRAVA, _PERDOA, Braveza
from roboteye.core.text import cortarLaco, pararNoLaco


def test_xingamento_responde_bravo_e_sobe_o_tom() -> None:
    braveza = Braveza()
    assert braveza.responder("você é burra") in _BRAVA
    assert braveza.responder("sua idiota") in _BRAVA
    assert braveza.responder("cala a boca") in _MUITO_BRAVA


def test_desculpa_depois_do_xingamento_e_aceita() -> None:
    braveza = Braveza()
    braveza.responder("robô inútil")
    assert braveza.responder("desculpa atlas") in _PERDOA
    assert braveza.responder("desculpa atlas") is None  # sem xingamento antes, vai ao modelo


def test_conversa_normal_fica_com_o_modelo() -> None:
    assert Braveza().responder("o que é um bit") is None


def test_cortar_laco_apara_a_repeticao() -> None:
    frase = "Um quilobyte vale mil bytes, como um terço de um terço de um terço de um terço"
    assert cortarLaco(frase) == "Um quilobyte vale mil bytes, como um terço."
    assert cortarLaco("É um bolo de chocolate com um bolo de chocolate dentro.") == (
        "É um bolo de chocolate."
    )


def test_cortar_laco_nao_mexe_em_frase_normal() -> None:
    frase = "A tensão é igual à resistência vezes a corrente."
    assert cortarLaco(frase) == frase


def test_cortar_laco_deixa_a_comparacao_inteira() -> None:
    """Era cortada no meio: "...enquanto a pilha é último."."""
    for frase in (
        "A fila usa primeiro a entrar, primeiro a sair, enquanto a pilha é "
        "último a entrar, primeiro a sair.",
        "Latitude é a distância em graus do equador e longitude é a distância em graus "
        "do meridiano de Greenwich.",
    ):
        assert cortarLaco(frase) == frase


def test_cortar_laco_apara_frase_longa_dita_duas_vezes() -> None:
    for meio in (" ", ", ", " e "):
        frase = f"Eu gosto de falar com você{meio}eu gosto de falar com você"
        assert cortarLaco(frase) == "Eu gosto de falar com você."


def test_cortar_laco_apara_a_terceira_vez_mesmo_separada() -> None:
    frase = (
        "Eu gosto de falar com você porque eu gosto de falar de tudo um pouco "
        "e eu gosto de falar sempre."
    )
    assert cortarLaco(frase) == (
        "Eu gosto de falar com você porque eu gosto de falar de tudo um pouco."
    )


def test_parar_no_laco_fecha_o_stream() -> None:
    lidos: list[str] = []

    def modelo():
        for palavra in ("um terço de " * 50).split(" "):
            lidos.append(palavra)
            yield palavra + " "

    texto = "".join(pararNoLaco(modelo()))
    assert len(lidos) < 20
    assert texto.count("terço") <= 4


def test_parar_no_laco_deixa_duas_citacoes() -> None:
    resposta = (
        "O curso de Engenharia de Computação é ótimo. A Engenharia de Computação forma gente."
    )
    assert "".join(pararNoLaco(iter(resposta.split(" ")))) == "".join(resposta.split(" "))


def test_falas_prontas_nao_marcam_genero() -> None:
    from roboteye.core.neutroPt import neutralize

    for fala in (*_BRAVA, *_MUITO_BRAVA, *_PERDOA):
        assert neutralize(fala) == fala
        assert not re.search(r"\b(xingad|chatead|brav|desculpad)[ao]\b", fala.lower()), fala
