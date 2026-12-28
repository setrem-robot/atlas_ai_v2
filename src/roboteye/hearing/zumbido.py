"""Tira o zumbido da rede elétrica do microfone, e percebe quando ele é o problema.

Medido no robô: 60 e 120 Hz puros a -6 dBFS o tempo todo, com a faixa da voz a
-62. O filtro anterior, de primeira ordem, tirava só uns 9 dB de 60 Hz; o que
sobrava era mais forte que qualquer pessoa, e o Vosk passava o dia ouvindo "um".

Este é um filtro de resposta finita, aplicado com uma convolução por bloco. Corta
mais de 70 dB na faixa da rede e, por não ter laço em Python, custa menos que o
de antes. O preço é atrasar o som em uns 20 ms.
"""

from __future__ import annotations

import math

import numpy as np

from roboteye.loggingSetup import getLogger

logger = getLogger(__name__)

#: Daqui para baixo não passa nada; daqui para cima passa tudo. Entre os dois,
#: o filtro sobe.
CORTA_ATE_HZ = 185.0
PASSA_DE_HZ = 285.0
#: Quanto cortar, em dB. Zumbido a -6 dBFS tem de sumir debaixo de voz a -40.
CORTE_DB = 70.0

#: Zumbido alto: acima disto ele come o espaço da voz já na placa.
ZUMBIDO_ALTO_DB = -20.0
#: Som filtrado acima disto conta como alguém falando perto.
VOZ_DB = -48.0
#: Quanto tempo de zumbido alto sem voz nenhuma até avisar.
SEM_VOZ_S = 120.0


def desenhar(cortaAte: float, passaDe: float, corteDb: float, taxa: int) -> np.ndarray:
    """Passa-alta de fase linear, pelo método da janela de Kaiser."""
    largura = 2 * math.pi * (passaDe - cortaAte) / taxa
    tamanho = int((corteDb - 8.0) / (2.285 * largura)) | 1  # ímpar: tem um centro
    centro = tamanho // 2
    corte = (cortaAte + passaDe) / taxa  # o meio da subida, sobre meia taxa
    janela = np.kaiser(tamanho, 0.1102 * (corteDb - 8.7))
    h = -corte * np.sinc(corte * (np.arange(tamanho) - centro)) * janela
    h[centro] += 1.0
    return h.astype(np.float32)


class FiltroDeRede:
    """O filtro, aplicado bloco a bloco sem degrau na emenda."""

    def __init__(self, taxa: int) -> None:
        self.h = desenhar(CORTA_ATE_HZ, PASSA_DE_HZ, CORTE_DB, taxa)
        self.resto: np.ndarray = np.zeros(len(self.h) - 1, dtype=np.float32)

    def aplicar(self, bloco: np.ndarray) -> np.ndarray:
        tudo = np.concatenate([self.resto, bloco.astype(np.float32, copy=False)])
        self.resto = tudo[-len(self.resto) :]
        return np.convolve(tudo, self.h, mode="valid")


def decibeis(potencia: float) -> float:
    return 10.0 * math.log10(potencia + 1e-12)


class VigiaDoZumbido:
    """Diz uma vez quando o microfone só entrega zumbido, e nenhuma voz."""

    def __init__(self) -> None:
        self.semVozS = 0.0
        self.avisei = False

    def medir(self, bruto: np.ndarray, limpo: np.ndarray, taxa: int) -> bool:
        """Conta um bloco. Verdadeiro no instante de avisar."""
        entrou = float(np.mean(bruto * bruto)) if bruto.size else 0.0
        ficou = float(np.mean(limpo * limpo)) if limpo.size else 0.0
        if decibeis(ficou) > VOZ_DB:
            self.semVozS = 0.0
            return False
        if decibeis(entrou) < ZUMBIDO_ALTO_DB:
            self.semVozS = 0.0
            self.avisei = False  # o zumbido passou: se voltar, vale dizer de novo
            return False
        self.semVozS += len(bruto) / taxa
        if self.avisei or self.semVozS < SEM_VOZ_S:
            return False
        self.avisei = True
        logger.warning(
            "microfone com zumbido: %.0f dBFS, e %.0f na faixa da voz ha %.0f s",
            decibeis(entrou),
            decibeis(ficou),
            self.semVozS,
        )
        return True
