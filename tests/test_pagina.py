"""O comportamento da página, rodando o script dela no node.

Sem node (o robô não tem) estes testes são pulados.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from roboteye.web.page import PAGE

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="precisa do node")


@pytest.fixture
def rodar(tmp_path: Path):
    script = tmp_path / "script.js"
    script.write_text(PAGE.split("<script>")[1].split("</script>")[0], encoding="utf-8")

    def executar(caso: str) -> dict:
        pronto = subprocess.run(
            [str(NODE), str(Path(__file__).with_name("pagina.js")), str(script), caso],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert pronto.returncode == 0, pronto.stderr
        return json.loads(pronto.stdout)

    return executar


def testSalvarSoMandaOQueMudou(rodar) -> None:
    """Voz e persona sem valor no `.env` eram gravadas com a primeira da lista."""
    enviado = [corpo for rota, corpo in rodar("salvar")["pedidos"] if rota == "/api/config"]
    assert enviado == [{"ROBOTEYE_VOICE_GAIN": "1.5"}]


def testErroDaAtualizacaoAparece(rodar) -> None:
    """O servidor responde 200 com `erro`, e a página dizia "atualizando…"."""
    aviso = rodar("atualizar")["vistos"]["resAtualizar"]
    assert aviso["texto"] == "sudo recusou"
    assert "ruim" in aviso["classe"]


def testNomeDoCelularNaoViraHtml(rodar) -> None:
    """O nome vem de quem se conectar pelo Bluetooth, e não há pareamento."""
    painel = rodar("nome")["vistos"]["estadoRobo"]["html"]
    assert "onerror" in painel
    assert "<img" not in painel


def testPinRecusadoVoltaParaAEntradaEParaDeConsultar(rodar) -> None:
    """Consultando com o PIN velho, a aba se bloqueava sozinha sem parar."""
    fim = rodar("pinVelho")
    assert fim["relogios"] == 0
    assert fim["vistos"]["entrada"]["escondido"] is False
    assert fim["vistos"]["conteudo"]["escondido"] is True


def testListaSemValorDizQueValeOPadrao(rodar) -> None:
    """Sem valor no `.env`, as listas ficavam em branco, sem dizer o que vale."""
    opcao = '<option value="">padrão do robô</option>'
    vistos = rodar("salvar")["vistos"]
    for campo in ("ROBOTEYE_VOICE", "ROBOTEYE_PERSONA"):
        assert vistos[campo]["html"] == opcao
    for campo in ("HEARING_MODEL_SIZE", "FACE_QUALITY", "FACE_FULLSCREEN"):
        lista = PAGE.split(f'<select id="ROBOTEYE_{campo}">')[1].split("</select>")[0]
        assert lista.strip().startswith(opcao)
