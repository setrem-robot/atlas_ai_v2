"""Testes do atualizador, com git de verdade e o resto do sistema de mentira.

`systemctl`, `curl`, `sleep` e o `pip` viram scripts que anotam o que foi pedido:
o que se confere é a decisão do script, não a máquina.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="script do robô, só Linux")

SCRIPT = Path(__file__).parent.parent / "scripts" / "atualizar.sh"


class Robo:
    """Um repositório publicado, o clone do robô e os comandos falsos."""

    def __init__(self, pasta: Path) -> None:
        self.pasta = pasta
        self.fonte = pasta / "fonte"
        self.repo = pasta / "robo"
        self.log = pasta / "chamadas.log"
        self.log.touch()
        (self.fonte / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.fonte / "scripts" / "atualizar.sh")
        (self.fonte / ".gitignore").write_text(".venv\n.env\n")
        self.git("init", "-q", "-b", "producao")
        self.publicar("v1")
        subprocess.run(["git", "clone", "-q", str(self.fonte), str(self.repo)], check=True)

        self.comando(self.repo / ".venv/bin/pip", "[ -e {p}/luz-cai ] && kill -9 $PPID; exit 0")
        # Uma versão "quebrada" está ativa, mas com um processo novo a cada olhada:
        # é o que se vê de um serviço reiniciando em laço.
        self.comando(
            pasta / "bin/systemctl",
            '[ "$1" = show ] || exit 0; '
            '[ "$(git -C {p}/robo log -1 --format=%s)" = quebrada ] && echo $RANDOM$$ || echo 42',
        )
        # `falta` conta por quantas consultas ela ainda estará respondendo.
        self.falta = pasta / "falta"
        self.falta.write_text("0")
        self.comando(
            pasta / "bin/curl",
            '[ -e {p}/sem-pagina ] && exit 1; case "$*" in *api/state*) n=$(cat {p}/falta); '
            '[ "$n" -gt 0 ] && echo $((n - 1)) > {p}/falta && echo \'{"ocupado": true}\';; esac; '
            "exit 0",
        )
        self.comando(pasta / "bin/sleep", "exit 0")

    def comando(self, caminho: Path, corpo: str) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        corpo = corpo.replace("{p}", str(self.pasta))
        caminho.write_text(f'#!/bin/bash\necho "{caminho.name} $*" >> {self.log}\n{corpo}\n')
        caminho.chmod(0o755)

    def git(self, *args: str) -> None:
        quem = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "-C", str(self.fonte), *quem, *args], check=True)

    def publicar(self, versao: str) -> None:
        """Publica uma versão que também muda as dependências."""
        (self.fonte / "pyproject.toml").write_text(versao)
        self.git("add", "-A")
        self.git("commit", "-qm", versao)

    def atualizar(self, *args: str, esperar: bool = False) -> list[str]:
        """Roda o script e devolve os `pip` e reinícios que ele pediu."""
        self.log.write_text("")
        agora = [] if esperar else ["--agora"]
        subprocess.run(
            [str(self.repo / "scripts/atualizar.sh"), *agora, *args],
            env={**os.environ, "PATH": f"{self.pasta / 'bin'}:{os.environ['PATH']}"},
            capture_output=True,
            timeout=60,
        )
        return [
            linha.split()[0] if linha.startswith("pip") else linha
            for linha in self.log.read_text().splitlines()
            if linha.startswith(("pip", "systemctl restart", "systemctl try-restart"))
        ]

    @property
    def versao(self) -> str:
        return (self.repo / "pyproject.toml").read_text()


REINICIO = ["systemctl restart roboteye", "systemctl try-restart roboteye-ble"]


@pytest.fixture
def robo(tmp_path: Path) -> Robo:
    return Robo(tmp_path)


def testVersaoBoaEntraEReiniciaAPonte(robo: Robo) -> None:
    robo.publicar("v2")
    assert robo.atualizar() == ["pip", *REINICIO]
    assert robo.versao == "v2"
    assert robo.atualizar() == [], "sem novidade, não mexe em nada"


@pytest.fixture
def respondendo(robo: Robo) -> Robo:
    """Um robô em que alguém pergunta algo enquanto o `pip` roda."""
    (robo.repo / ".env").write_text("ROBOTEYE_WEB_PIN=424242\n")
    robo.comando(robo.repo / ".venv/bin/pip", "echo 4 > {p}/falta")
    robo.publicar("v2")
    return robo


def testPerguntaFeitaDuranteOPipNaoECortada(respondendo: Robo) -> None:
    """C-10: só se olhava antes do `pip`, que no Pi leva minutos."""
    assert respondendo.atualizar(esperar=True) == ["pip", *REINICIO]
    chamadas = respondendo.log.read_text().splitlines()
    doPip = next(n for n, linha in enumerate(chamadas) if linha.startswith("pip"))
    doReinicio = chamadas.index("systemctl restart roboteye")
    assert sum("api/state" in linha for linha in chamadas[doPip:doReinicio]) == 5


def testConversaSemFimNaoPrendeAAtualizacaoNoMeio(respondendo: Robo) -> None:
    respondendo.comando(respondendo.repo / ".venv/bin/pip", "echo 9999 > {p}/falta")
    assert respondendo.atualizar(esperar=True)[:2] == ["pip", REINICIO[0]]
    assert respondendo.versao == "v2"


def testOcupadaAntesDeComecarFicaParaDepois(respondendo: Robo) -> None:
    respondendo.falta.write_text("9999")
    assert respondendo.atualizar(esperar=True) == []
    assert respondendo.versao == "v1"


def testAVoltaReinstalaAsDependencias(robo: Robo) -> None:
    """AT-10: voltava o código e deixava as dependências da versão que falhou."""
    robo.publicar("quebrada")
    assert robo.atualizar() == ["pip", *REINICIO, "pip", *REINICIO]
    assert robo.versao == "v1"


def testVersaoRecusadaNaoETentadaDeNovo(robo: Robo) -> None:
    robo.publicar("quebrada")
    robo.atualizar()
    assert robo.atualizar() == [], "derrubaria a face em todo arranque"

    robo.publicar("v3")
    robo.atualizar()
    assert robo.versao == "v3"


def testForcarTentaAVersaoRecusada(robo: Robo) -> None:
    robo.publicar("quebrada")
    robo.atualizar()
    assert "pip" in robo.atualizar("--forcar")


def testLuzQueCaiNoPipNaoDeixaPelaMetade(robo: Robo) -> None:
    robo.publicar("v2")
    (robo.pasta / "luz-cai").touch()
    assert robo.atualizar() == ["pip"]

    (robo.pasta / "luz-cai").unlink()
    assert robo.atualizar() == ["pip", *REINICIO]
    assert robo.versao == "v2"


def testLuzQueCaiNaVoltaTerminaDeVoltar(robo: Robo) -> None:
    robo.publicar("quebrada")
    robo.atualizar()
    git = robo.repo / ".git"
    v1 = (git / "refs/heads/producao").read_text()
    (git / "atualizacao-em-curso").write_text(v1)

    assert robo.atualizar() == ["pip", *REINICIO]
    assert robo.versao == "v1"
    assert robo.atualizar() == []


def testPaginaMudaDesfazAAtualizacao(robo: Robo) -> None:
    robo.publicar("v2")
    (robo.pasta / "sem-pagina").touch()
    robo.atualizar()
    assert robo.versao == "v1"


def testComAPaginaDesligadaAAtualizacaoVale(robo: Robo) -> None:
    (robo.repo / ".env").write_text("ROBOTEYE_WEB_ENABLED=false\n")
    robo.publicar("v2")
    (robo.pasta / "sem-pagina").touch()
    robo.atualizar()
    assert robo.versao == "v2"
