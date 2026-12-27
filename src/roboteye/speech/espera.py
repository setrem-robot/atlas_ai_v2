"""O que ela diz quando a resposta demora: "Hmm, deixa eu ver".

Silêncio depois da pergunta parece que o robô travou. As frases são sintetizadas
antes, na voz de cada motor, e ficam na memória: na hora saem sem custo nenhum,
com ou sem internet. Quem decide a hora é o locutor (`Speaker.esperarResposta`).
"""

from __future__ import annotations

import random
import threading
from collections.abc import Callable, Iterable

from roboteye.loggingSetup import getLogger
from roboteye.speech.base import SpeechChunk, TTSEngine

logger = getLogger(__name__)

#: Quanto a resposta pode demorar em silêncio, contado de quando ela começa a pensar.
ESPERA_S = 1.0

FRASES = (
    "Hmm, deixa eu ver.",
    "Só um instante.",
    "Deixa eu pensar.",
    "Já te respondo.",
    "Um momentinho.",
)


class FrasesDeEspera:
    def __init__(
        self,
        engine: TTSEngine,
        sintetizar: Callable[[TTSEngine, str], Iterable[SpeechChunk]],
    ) -> None:
        self.engine = engine
        self.sintetizar = sintetizar
        #: O áudio pronto, por motor: a frase sai na voz que vai responder.
        self.prontas: dict[str, dict[str, tuple[SpeechChunk, ...]]] = {}
        self.anterior = ""
        self.preparando = threading.Lock()

    def vozes(self) -> tuple[TTSEngine, ...]:
        """A voz em uso, e a reserva se houver."""
        comReserva = getattr(self.engine, "vozes", None)
        return comReserva() if comReserva is not None else (self.engine,)

    def preparar(self) -> None:
        """Sintetiza em segundo plano o que faltar. Barato quando não falta nada.

        A voz de rede pode não responder no arranque: por isso é chamado de novo
        ao fim de cada resposta.
        """
        if all(len(self.prontas.get(voz.name, ())) == len(FRASES) for voz in self.vozes()):
            return
        threading.Thread(target=self.trabalhar, name="frases-de-espera", daemon=True).start()

    def trabalhar(self) -> None:
        if not self.preparando.acquire(blocking=False):
            return
        try:
            for voz in self.vozes():
                guardadas = self.prontas.setdefault(voz.name, {})
                try:
                    for frase in FRASES:
                        if frase not in guardadas:
                            guardadas[frase] = tuple(self.sintetizar(voz, frase))
                except Exception as exc:
                    logger.info("frases de espera da voz %s ficam para depois: %s", voz.name, exc)
        finally:
            self.preparando.release()

    def escolher(self) -> tuple[SpeechChunk, ...]:
        """Uma frase na voz em uso, diferente da anterior. Vazio se não há pronta."""
        guardadas = dict(self.prontas.get(self.vozes()[0].name, {}))
        opcoes = [frase for frase in guardadas if frase != self.anterior]
        if not opcoes:
            return ()
        self.anterior = random.choice(opcoes)
        logger.info("a resposta demora; dizendo: %s", self.anterior)
        return guardadas[self.anterior]
