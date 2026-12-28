"""Configuracao de logging da aplicacao."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path

_CONFIGURED = False

_LEVEL_COLORS = {
    logging.DEBUG: "\033[36m",
    logging.INFO: "\033[32m",
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[1;31m",
}
_RESET = "\033[0m"

#: O console do kernel: a mesma tela em que a face desenha. Terminal de SSH e de
#: desktop (`/dev/pts/N`) não é.
CONSOLE_DO_ROBO = re.compile(r"/dev/(tty\d+|console)")
#: Para onde vai o que apareceria nele. Recomeça a cada vez que o robô liga.
ARQUIVO_DE_LOG = Path.home() / ".cache" / "roboteye" / "roboteye.log"


def tirarDaTelaDoRobo(*saidas: int) -> bool:
    """Manda para o arquivo de log as saídas que cairiam na tela do robô.

    A face cobre o console, mas o que foi escrito nele aparece antes de ela abrir
    e quando ela fecha. A troca é no descritor, e não no `sys.stderr`: o ALSA, o
    PortAudio e o Vosk escrevem nele direto, em C. Como serviço não muda nada,
    porque ali tudo já vai para o journal.
    """
    naTela = [saida for saida in saidas if ehConsoleDoRobo(saida)]
    if not naTela:
        return False
    try:
        ARQUIVO_DE_LOG.parent.mkdir(parents=True, exist_ok=True)
        arquivo = os.open(ARQUIVO_DE_LOG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    except OSError:
        arquivo = os.open(os.devnull, os.O_WRONLY)
    sys.stdout.flush()
    for saida in naTela:
        os.dup2(arquivo, saida)
    os.close(arquivo)
    return True


def ehConsoleDoRobo(saida: int) -> bool:
    try:
        return CONSOLE_DO_ROBO.fullmatch(os.ttyname(saida)) is not None
    except (OSError, AttributeError):  # não é terminal, ou é Windows
        return False


class ConsoleFormatter(logging.Formatter):
    """Formato compacto, com cor apenas quando a saida e um terminal."""

    def __init__(self, *, colorize: bool) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
            datefmt="%H:%M:%S",
        )
        self.colorize = colorize

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if not self.colorize:
            return message
        color = _LEVEL_COLORS.get(record.levelno)
        return f"{color}{message}{_RESET}" if color else message


def configureLogging(level: str = "INFO") -> None:
    """Instala o handler de console. Chamadas repetidas apenas ajustam o nivel."""
    global _CONFIGURED

    root = logging.getLogger()
    resolved = getattr(logging, level.upper(), logging.INFO)

    if not _CONFIGURED:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(ConsoleFormatter(colorize=sys.stderr.isatty()))
        root.addHandler(handler)
        # Bibliotecas HTTP sao verbosas demais em DEBUG.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        _CONFIGURED = True

    root.setLevel(resolved)


def getLogger(name: str) -> logging.Logger:
    """Logger nomeado dentro do namespace da aplicacao."""
    return logging.getLogger(name)
