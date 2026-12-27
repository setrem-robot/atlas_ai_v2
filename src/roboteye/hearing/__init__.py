"""Escuta: microfone e reconhecimento de fala."""

from roboteye.hearing.base import (
    AvisaAoFecharFrase,
    AvisaSemMicrofone,
    HearingError,
    Ouvido,
    Transcricao,
)
from roboteye.hearing.factory import createEars
from roboteye.hearing.gatilho import dirigidoAoRobo

__all__ = [
    "AvisaAoFecharFrase",
    "AvisaSemMicrofone",
    "HearingError",
    "Ouvido",
    "Transcricao",
    "createEars",
    "dirigidoAoRobo",
]
