"""Percebe o nome do robô enquanto a pessoa ainda fala.

A frase só fecha meio segundo depois de a pessoa calar, e esperar isso para reagir
faz quem chamou repetir o nome. Aqui sai só o "ouvi meu nome": quem decide se há
pergunta, e qual, continua sendo a frase inteira (`gatilho.py`).

**Para trocar de detector**, escreva outra classe com os dois métodos do protocolo
e passe-a em `VoskEars(criarDetector=...)`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from roboteye.hearing.gatilho import simplificar


class DetectorDoNome(Protocol):
    def ouvir(self, bloco: bytes) -> bool:
        """Recebe 30 ms de som já filtrado (int16, 16 kHz, mono).

        Verdadeiro uma vez por frase, assim que o nome termina.
        """
        ...

    def recomecar(self) -> None:
        """A frase fechou, ou o microfone reabriu: o que vem agora é outra."""
        ...


class NomeNoParcial:
    """O detector padrão: procura o nome no que o Vosk já entendeu da frase."""

    def __init__(self, lerParcial: Callable[[], str], palavra: str) -> None:
        self.lerParcial = lerParcial
        self.alvo = simplificar(palavra).strip()
        self.ouvi = False

    def ouvir(self, bloco: bytes) -> bool:
        if self.ouvi or not self.alvo:
            return False
        self.ouvi = self.alvo in simplificar(self.lerParcial()).split()
        return self.ouvi

    def recomecar(self) -> None:
        self.ouvi = False
