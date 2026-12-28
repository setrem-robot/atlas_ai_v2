"""Nada técnico no console por baixo da face, nem do Python nem das bibliotecas em C."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from roboteye import cli, loggingSetup

pty = pytest.importorskip("pty")

#: Escreve como o ALSA escreve: direto no descritor, sem passar pelo Python.
ROBO = """
import ctypes, re, sys
from pathlib import Path
from roboteye import loggingSetup
loggingSetup.CONSOLE_DO_ROBO = re.compile(sys.argv[1])
loggingSetup.ARQUIVO_DE_LOG = Path(sys.argv[2])
loggingSetup.tirarDaTelaDoRobo(1, 2)
loggingSetup.configureLogging()
loggingSetup.getLogger("x").error("PortAudio -9996")
print("aviso do pygame")
msg = b"ALSA lib pcm_dsnoop.c: unable to open slave\\n"
ctypes.CDLL(None).write(2, msg, len(msg))
raise RuntimeError("queda ao sair")
"""


def rodar(tmp_path: Path, console: str) -> tuple[str, str]:
    """O que apareceu no terminal, e o que foi para o arquivo."""
    mestre, escravo = pty.openpty()
    log = tmp_path / "pasta" / "roboteye.log"
    subprocess.run(
        [sys.executable, "-c", ROBO, console, str(log)],
        stdin=subprocess.DEVNULL,
        stdout=escravo,
        stderr=escravo,
        timeout=30,
    )
    os.set_blocking(mestre, False)
    try:
        tela = os.read(mestre, 65536).decode()
    except BlockingIOError:
        tela = ""
    os.close(escravo)
    os.close(mestre)
    return tela, log.read_text() if log.exists() else ""


TECNICO = ["PortAudio -9996", "aviso do pygame", "ALSA lib", "queda ao sair"]


def testNoConsoleDoRoboVaiTudoParaOArquivo(tmp_path) -> None:
    tela, log = rodar(tmp_path, r"/dev/pts/\d+")
    assert tela == ""
    assert all(texto in log for texto in TECNICO), log


def testPorSshOLogContinuaNoTerminal(tmp_path) -> None:
    tela, log = rodar(tmp_path, loggingSetup.CONSOLE_DO_ROBO.pattern)
    assert all(texto in tela for texto in TECNICO), tela
    assert log == ""


@pytest.mark.parametrize(
    ("terminal", "daTela"),
    [("/dev/tty1", True), ("/dev/console", True), ("/dev/pts/0", False), ("/dev/ttyS0", False)],
)
def testSoOConsoleDoKernelEATelaDoRobo(monkeypatch, terminal, daTela) -> None:
    monkeypatch.setattr(os, "ttyname", lambda saida: terminal)
    assert loggingSetup.ehConsoleDoRobo(2) is daTela


@pytest.mark.parametrize(
    ("comando", "saidas"), [("face", [(1, 2)]), ("run", [(2,)]), ("chat", []), ("doctor", [])]
)
def testQuemAbreAFaceLimpaATela(monkeypatch, comando, saidas) -> None:
    tiradas: list[tuple[int, ...]] = []
    monkeypatch.setattr(cli, "tirarDaTelaDoRobo", lambda *s: tiradas.append(s))
    nome = f"command{comando.capitalize()}"
    monkeypatch.setattr(cli, nome, lambda args, settings: 0)
    assert cli.main([comando]) == 0
    assert tiradas == saidas
