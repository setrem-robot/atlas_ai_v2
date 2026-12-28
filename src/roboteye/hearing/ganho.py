"""Baixa o ganho do microfone quando a captura estoura.

Som cortado no topo não tem conserto depois: medido no robô, com o ganho em 13 de
16, 19% das amostras batiam no máximo e o Vosk só ouvia "um". Em 8 de 16, nenhuma.

O ganho só desce. Subir sozinho faria o robô procurar o limite a cada silêncio, e
estourar de novo na primeira pessoa que falasse.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from roboteye.loggingSetup import getLogger

logger = getLogger(__name__)

#: Amostra daqui para cima conta como estourada, para os dois lados.
#:
#: Abaixo de 1 porque a placa do robô corta torto (em +0,94 e em -1,00), e para
#: sobrar lugar para a voz em cima do zumbido. Partindo de 13, com 0,99 a descida
#: parava em 11, com 4% de uma voz forte ainda cortada; com 0,75 para em 9, quase
#: sem corte. Mais baixo que isto, quem fala alto já faria o ganho descer.
TOPO = 0.75
#: Fração de amostras no topo que já estraga a voz.
MUITAS = 0.01
#: O estouro tem de aparecer em todas as janelas seguidas: 2 s ao todo. Numa
#: conta só, um grito de meio segundo bastaria para passar de 1%.
JANELA_S = 0.2
JANELAS = 10

#: Cada passo é 1/16 do curso, um ponto na placa deste robô.
PASSOS = 16
#: Abaixo de 1/4 do curso não desce: a voz ficaria baixa demais.
PISO = 0.25

#: O `amixer` responde em milissegundos; passou disto, travou.
AMIXER_S = 3.0
#: Os mesmos nomes que o `configurar-audio.sh` tenta.
CONTROLES = ("Mic", "Capture")
ASOUND = Path("/proc/asound")


class SemGanho(Exception):
    """Não dá para baixar o ganho desta placa."""


def placaGravando() -> str:
    """O número da placa que está gravando agora.

    Vem do ALSA, e não da configuração: o microfone pode ter sido aberto pelo
    padrão do sistema, e o `amixer` sem placa mexeria na da caixa de som.
    """
    gravando = set()
    for estado in ASOUND.glob("card[0-9]*/pcm*c/sub*/status"):
        with contextlib.suppress(OSError):
            if "RUNNING" in estado.read_text():
                gravando.add(estado.parts[-4].removeprefix("card"))
    if len(gravando) != 1:
        raise SemGanho(f"nao sei qual placa e a do microfone ({len(gravando)} gravando)")
    return gravando.pop()


def amixer(placa: str, *args: str) -> str:
    try:
        return subprocess.run(
            ["amixer", "-c", placa, *args],
            capture_output=True,
            text=True,
            timeout=AMIXER_S,
        ).stdout  # controle que não existe devolve vazio
    except (OSError, subprocess.SubprocessError) as exc:
        raise SemGanho(f"amixer falhou na placa {placa}: {type(exc).__name__}") from exc


def lerGanho(saida: str) -> tuple[int, int, int] | None:
    """Mínimo, máximo e valor da captura no que o `amixer` escreveu."""
    limites = re.search(r"Limits:.*Capture (\d+) - (\d+)", saida)
    valores = re.findall(r"Capture (\d+) \[", saida)
    if not limites or not valores:
        return None
    return int(limites[1]), int(limites[2]), max(map(int, valores))


def acharControle(placa: str) -> tuple[str, tuple[int, int, int]]:
    for controle in CONTROLES:
        ganho = lerGanho(amixer(placa, "sget", controle))
        if ganho:
            return controle, ganho
    raise SemGanho(f"a placa {placa} nao tem controle de ganho do microfone")


def descerUmDegrau() -> None:
    placa = placaGravando()
    controle, (minimo, maximo, atual) = acharControle(placa)
    piso = minimo + round((maximo - minimo) * PISO)
    if atual <= piso:
        raise SemGanho(f"o ganho da placa {placa} ja esta no piso ({atual} de {maximo})")
    novo = max(piso, atual - max(1, (maximo - minimo) // PASSOS))
    # `capture`: sem ele o mesmo número iria para o retorno do microfone na caixa.
    ficou = lerGanho(amixer(placa, "sset", controle, "capture", str(novo)))
    if ficou is None or ficou[2] >= atual:
        raise SemGanho(f"a placa {placa} nao obedeceu ao ganho novo")
    logger.info(
        "microfone estourando: ganho da placa %s baixou de %d para %d (maximo %d)",
        placa,
        atual,
        ficou[2],
        maximo,
    )


class VigiaDoEstouro:
    """Conta o estouro de uma captura. Placa trocada abre outra, e outro vigia."""

    def __init__(self, queixas: set[str], aoBaixar: Callable[[], None] | None = None) -> None:
        #: O que já foi para o log. É de quem abre a captura: reabrir o
        #: microfone não repete a linha.
        self.queixas = queixas
        #: Avisado, fora da thread do áudio, a cada degrau que desceu.
        self.aoBaixar = aoBaixar
        self.desistiu = False
        self.baixando: threading.Thread | None = None
        self.esquecer()

    def esquecer(self) -> None:
        """Recomeça a conta. Enquanto a Atlas fala, o som alto é o dela."""
        self.janelas = 0
        self.amostras = 0
        self.noTopo = 0

    def medir(self, bruto: np.ndarray, taxa: int) -> None:
        """Conta um bloco como veio da placa. Chamado na thread do áudio."""
        if self.desistiu or (self.baixando is not None and self.baixando.is_alive()):
            return
        self.amostras += len(bruto)
        self.noTopo += int(np.count_nonzero(np.abs(bruto) >= TOPO))
        if self.amostras < taxa * JANELA_S:
            return
        estourou = self.noTopo > self.amostras * MUITAS
        seguidas = self.janelas + 1 if estourou else 0
        self.esquecer()
        self.janelas = seguidas
        if seguidas < JANELAS:
            return
        self.esquecer()
        # Em outra thread: o `amixer` é um processo, e esperar por ele aqui
        # perderia áudio.
        self.baixando = threading.Thread(target=self.baixar, name="ganho-do-mic", daemon=True)
        self.baixando.start()

    def baixar(self) -> None:
        try:
            descerUmDegrau()
            if self.aoBaixar is not None:
                self.aoBaixar()
        except Exception as exc:
            # Amplo de propósito: qualquer falha não tratada mataria só esta
            # thread, e o estouro abriria outra a cada 2 s, para sempre.
            self.desistiu = True
            motivo = str(exc) if isinstance(exc, SemGanho) else f"erro {type(exc).__name__}"
            if motivo not in self.queixas:
                self.queixas.add(motivo)
                logger.warning("microfone estourando, e o ganho fica como esta: %s", motivo)
