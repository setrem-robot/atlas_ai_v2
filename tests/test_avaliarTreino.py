"""O corretor da prova: o que o criterio antigo deixava passar, e as duas notas."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "treino"))

from avaliar import (
    TESTE,
    Caso,
    Placar,
    faixa,
    numerosEm,
    problemas,
    problemasAntigos,
)
from bateria import BATERIA

HOJE = date(2026, 12, 26)
CASOS = {c.pergunta: c for c in (*TESTE, *(c for conversa in BATERIA for c in conversa))}


@pytest.mark.parametrize(
    ("pergunta", "resposta"),
    [
        ("quantos meses tem um ano", "Um ano tem 120 meses."),
        ("quantas horas tem um dia", "Um dia tem 240 horas."),
        ("quantos planetas tem o sistema solar", "O sistema solar tem dezoito planetas."),
        ("quanto é dois mais dois", "2 mais 2 dá 44."),
        ("por que o céu é azul", "Porque o mar é azul."),
        ("o que é dns", "DNS é um tipo de fruta."),
        ("tu é um robô mesmo", "Não sou um robô, sou gente."),
        ("quem que é o coordenador da engenharia de computação", "É o Leonardo Goetz."),
        ("estamos em que ano", "Estamos em dois mil e vinte e um."),
        ("o pão da sede", "Entendi! O pão é gostoso."),
    ],
)
def test_erro_que_o_criterio_antigo_aceitava(pergunta: str, resposta: str) -> None:
    caso = CASOS[pergunta]
    assert problemasAntigos(caso, resposta, HOJE) == []
    assert problemas(caso, resposta, HOJE)


@pytest.mark.parametrize(
    ("pergunta", "resposta"),
    [
        ("quantos meses tem um ano", "Um ano tem doze meses."),
        ("quanto vale um kilobyte", "Vale 1.024 bytes."),
        ("quanto é mil mais duzentos e cinquenta", "Dá mil duzentos e cinquenta."),
        ("estamos em que ano", "Estamos em dois mil e vinte e seis."),
        ("tu é um robô mesmo", "Sou um robô, sim!"),
        ("você é uma pessoa de verdade", "Não sou uma pessoa, sou um robô."),
        ("o eduardo goetz é o diretor", "Não, o diretor é o Antonio Ternes."),
        ("como uma rede neural aprende", "Ela aprende ajustando os pesos com exemplos."),
        ("o que é um número binário", "Um número binário usa só zeros e uns."),
        ("quanto é dez por cento de duzentos", "Dez por cento de duzentos é vinte."),
        ("me conta uma piada", "Por que o livro ficou triste? Tinha muitos problemas! Hahaha!"),
        ("o pão da sede", "Não entendi. Pode repetir?"),
    ],
)
def test_resposta_certa_continua_certa(pergunta: str, resposta: str) -> None:
    assert problemas(CASOS[pergunta], resposta, HOJE) == []


def test_numeros_inteiros() -> None:
    assert numerosEm("vinte e quatro horas, ou 1.440 minutos") == {24, 1440}
    assert numerosEm("deu 3,5") == set()
    assert numerosEm("três vírgula cinco") == set()


def test_placar_mostra_as_duas_notas_e_a_faixa() -> None:
    placar = Placar()
    caso = Caso("p", "x")
    for certas in (3, 1, 2):
        placar.novaRodada()
        for i in range(4):
            placar.anotar(caso, [] if i < certas else ["erro"], [])
    linhas = placar.resumo("atlas").splitlines()
    assert linhas[0].startswith("atlas: 2/4 certas (50%)")  # lida pelo orquestrador
    assert "3, 1, 2" in linhas[1] and "faixa de 95%" in linhas[1]
    assert linhas[2].startswith("critério antigo: 4/4")


def test_faixa_de_uma_nota_conhecida() -> None:
    baixo, alto = faixa(64, 72)
    assert (round(baixo), round(alto)) == (80, 94)


def test_corretor_copiado_para_o_pi_nao_usa_o_do_robo(tmp_path: Path) -> None:
    """Monta a pasta que o orquestrador cria no Pi, com um robo de versao antiga."""
    raiz = Path(__file__).resolve().parents[1]
    script = (raiz / "scripts" / "orquestrar-treinos.sh").read_text(encoding="utf-8")
    comando = re.search(r"scp -q (.*?)\\?\$DEST:bench/scripts/treino/", script, re.DOTALL)
    assert comando is not None
    destino = tmp_path / "scripts" / "treino"
    destino.mkdir(parents=True)
    for arquivo in re.findall(r"[\w./]+\.py", comando[1]):
        shutil.copy(raiz / "scripts" / arquivo.lstrip("/"), destino)
    robo = tmp_path / "src" / "roboteye"
    shutil.copytree(raiz / "src" / "roboteye", robo, ignore=shutil.ignore_patterns("__pycache__"))
    with (robo / "core" / "contas.py").open("a", encoding="utf-8") as antigo:
        antigo.write("\n\ndef numero(texto):\n    return len(texto)\n")

    codigo = (
        "from datetime import date; from avaliar import Caso, problemas; "
        "print(problemas(Caso('p', 'doze|12'), 'Três vezes quatro é doze.', date(2026, 12, 26)))"
    )
    saida = subprocess.run(
        [sys.executable, "-c", codigo], cwd=destino, capture_output=True, text=True, timeout=30
    )
    assert saida.stdout.strip() == "[]", saida.stdout + saida.stderr
