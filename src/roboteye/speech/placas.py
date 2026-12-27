"""A lista de placas de som do PortAudio, refeita quando uma placa e plugada.

O PortAudio lista as placas uma vez, ao iniciar, e nunca mais. O robo que ligou
sem a placa USB podia tentar abrir o som para sempre: a placa plugada depois nao
existia para ele. Reproduzido com o PortAudio 19.6 (o do Pi): sem refazer a
lista, `Error querying device -1`; refeita, abre.

Refazer fecha tudo o que esta aberto, e a escuta e a voz moram em threads
diferentes do mesmo processo. Por isso as duas dizem aqui quando estao usando o
som, e a lista so e refeita com ninguem usando.

O microfone fica aberto o tempo todo. Quando e a voz que nao acha a placa dela,
ela deixa um pedido, e a escuta fecha o microfone, refaz a lista e o reabre. A
frase que falhou se perde; a voz volta numa das seguintes.

E a escuta tambem vigia: a cada segundo ela compara o retrato das placas com o da
ultima lista. Mudou e sossegou, a lista e refeita sem esperar ninguem falar.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from roboteye.loggingSetup import getLogger

logger = getLogger(__name__)

#: O que muda quando uma placa entra ou sai, ou quando o `configurar-audio.sh`
#: aponta o padrao do sistema para ela.
SINAIS = (Path("/proc/asound/cards"), Path("/proc/asound/pcm"), Path("/etc/asound.conf"))
#: Os dispositivos em si. A placa aparece em `/proc` antes de o udev dar acesso a
#: eles, e uma lista feita nesse meio-tempo sai sem ela.
DISPOSITIVOS = Path("/dev/snd")

#: Por quanto tempo insistir depois de uma mudanca: a placa aparece em `/proc`
#: antes de o udev liberar os dispositivos dela.
RECENTE_S = 60.0
#: Sem mudanca nenhuma, de quanto em quanto tempo refazer assim mesmo.
SEM_MUDANCA_S = 300.0
#: De quanto em quanto tempo olhar se uma placa entrou ou saiu.
OLHAR_S = 1.0


def retrato() -> tuple[str | None, ...]:
    """O estado das placas agora, barato de ler e de comparar."""
    partes: list[str | None] = []
    for arquivo in SINAIS:
        try:
            partes.append(arquivo.read_text(errors="replace"))
        except OSError:
            partes.append(None)
    try:
        nos = sorted(DISPOSITIVOS.iterdir())
        partes.append(" ".join(f"{no.name}:{os.access(no, os.R_OK | os.W_OK)}" for no in nos))
    except OSError:
        partes.append(None)
    return tuple(partes)


class Placas:
    """Quem esta usando o som, e quando vale refazer a lista."""

    def __init__(self) -> None:
        self.trava = threading.Lock()
        self.usos = 0
        #: Sobe a cada lista nova: um indice de placa de antes ja nao vale.
        self.geracao = 0
        #: O retrato de quando a lista foi feita, e o da ultima olhada.
        self.visto = retrato()
        self.olhado = self.visto
        self.olhadoEm = 0.0
        self.mudouEm = time.monotonic()
        self.refeitaEm = 0.0
        #: A voz precisa de uma lista nova, e o microfone esta aberto.
        self.pedido = False
        #: Pede a voz que solte a placa se estiver calada (ver `SoundDeviceSink`).
        self.soltarVoz: Callable[[], None] | None = None
        #: Avisado depois da lista refeita porque uma placa entrou ou saiu.
        self.aoMudar: Callable[[], None] | None = None
        self.devoAvisar = False

    @contextlib.contextmanager
    def usando(self) -> Iterator[None]:
        """Cerca o uso do som, da procura da placa ate o stream fechar."""
        self.ocupar()
        try:
            yield
        finally:
            self.liberar()

    def ocupar(self) -> None:
        with self.trava:
            self.usos += 1

    def liberar(self) -> None:
        with self.trava:
            self.usos = max(0, self.usos - 1)

    def novidade(self) -> bool:
        """Se uma placa entrou ou saiu e a lista ainda nao sabe.

        So depois de duas olhadas iguais: plugar uma placa muda varias coisas em
        sequencia, e cada lista refeita fecha o microfone por um instante.
        """
        agora = time.monotonic()
        if agora - self.olhadoEm < OLHAR_S:
            return False
        self.olhadoEm = agora
        antes, self.olhado = self.olhado, retrato()
        return self.olhado != self.visto and self.olhado == antes

    def chamando(self, *, olhar: bool) -> bool:
        """Se a escuta deve soltar o microfone para a lista ser refeita."""
        if olhar and self.novidade():
            self.pedido = True
        return self.pedido

    def aguardar(self, segundos: float, dormir: Callable[[float], object]) -> bool:
        """Espera ate a proxima tentativa; True se uma placa mudou antes disso.

        `dormir` devolve algo verdadeiro quando o robo esta encerrando.
        """
        while segundos > 0:
            if dormir(min(segundos, OLHAR_S)):
                return False
            if self.novidade():
                return True
            segundos -= OLHAR_S
        return False

    def atender(self) -> bool:
        """Refaz a lista que a voz pediu. Chamado com o microfone ja fechado."""
        if not self.pedido:
            return False
        self.pedido = False
        self.refazer()
        return True

    def refazer(self, *, pedir: bool = False) -> bool:
        """Refaz a lista, se valer a pena e ninguem estiver usando o som.

        Com `pedir`, se houver alguem usando, a escuta e chamada a soltar.
        """
        agora = time.monotonic()
        atual = retrato()
        if atual != self.visto:
            self.mudouEm = agora
            self.devoAvisar = True
        elif agora - self.mudouEm > RECENTE_S and agora - self.refeitaEm < SEM_MUDANCA_S:
            return False

        if self.soltarVoz is not None:
            self.soltarVoz()
        with self.trava:
            if self.usos:
                self.pedido = self.pedido or pedir
                return False
            # So agora: se alguem estava usando, a mudanca continua por ver.
            self.visto = atual
            self.refeitaEm = agora
            try:
                import sounddevice as sd

                # Sem equivalente publico: e assim que o proprio `sounddevice`
                # liga e desliga o PortAudio. Desligar falha se a tentativa
                # anterior nao conseguiu ligar, e ai so falta ligar.
                with contextlib.suppress(Exception):
                    sd._terminate()
                sd._initialize()
            except Exception as exc:
                logger.debug("nao consegui refazer a lista de placas: %s", exc)
                return False
            self.geracao += 1
            self.pedido = False
        logger.debug("lista de placas de som refeita")
        if self.devoAvisar and self.aoMudar is not None:
            self.devoAvisar = False
            self.aoMudar()
        return True


#: Uma so, como o PortAudio: ele e do processo inteiro.
placas = Placas()
