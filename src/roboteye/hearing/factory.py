"""Construcao do ouvido a partir da configuracao."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from roboteye.hearing.base import Ouvido
from roboteye.hearing.gatilho import simplificar

if TYPE_CHECKING:
    from pathlib import Path

    from roboteye.config import HearingSettings
    from roboteye.hearing.nome import DetectorDoNome
    from roboteye.hearing.voskEars import VoskEars


def createEars(settings: HearingSettings) -> Ouvido | None:
    """Instancia o ouvido pedido, ou None quando a escuta esta desligada."""
    if not settings.enabled or settings.backend == "null":
        return None

    match settings.backend:
        case "whisper":
            from roboteye.hearing.whisperEars import WhisperEars
            from roboteye.speech.devices import resolverEntrada

            return WhisperEars(
                settings.model,
                device=resolverEntrada(settings.device),
                resolver=lambda: resolverEntrada(settings.device),
                cpuThreads=settings.cpuThreads,
                modelDir=str(settings.modelPath),
                # 0 quer dizer "meça a sala": o microfone entende `None`.
                limiar=settings.limiar or None,
            )
        case "vosk":
            from roboteye.hearing.voskEars import VoskEars
            from roboteye.speech.devices import resolverEntrada

            criar = None
            # A rede so aprendeu "Atlas": com outro nome, ela vetaria todos.
            if settings.nomeDetector and simplificar(settings.wakeWord).strip() == "atlas":
                criar = detectorComSom(settings.wakeWord, settings.modelPath / "nome")
            return VoskEars(
                settings.modelPath / settings.voskModel,
                palavra=settings.wakeWord,
                criarDetector=criar,
                device=resolverEntrada(settings.device),
                resolver=lambda: resolverEntrada(settings.device),
            )
        case other:  # pragma: no cover - config.py ja valida
            raise ValueError(f"backend de escuta desconhecido: {other!r}")


def detectorComSom(palavra: str, pasta: Path) -> Callable[[VoskEars], DetectorDoNome]:
    from roboteye.hearing.nomeSom import criarDetector

    # O parcial e lido na hora: na construcao do ouvido ele ainda nao existe.
    return lambda ouvido: criarDetector(lambda: ouvido.parcial, palavra, pasta)
