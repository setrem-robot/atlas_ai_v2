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
        self.comando(pasta / "bin/curl", "[ ! -e {p}/sem-pagina ]")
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

    def atualizar(self, *args: str) -> list[str]:
        """Roda o script e devolve os `pip` e reinícios que ele pediu."""
        self.log.write_text("")
        subprocess.run(
            [str(self.repo / "scripts/atualizar.sh"), "--agora", *args],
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
