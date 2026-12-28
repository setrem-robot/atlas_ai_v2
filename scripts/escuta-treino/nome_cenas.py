"""O que os scripts do detector do nome têm em comum: cenas de teste e extrator.

As pastas de `--pasta` (grandes, fora do repositório):
  banco/<voz>/NNN.wav   as frases de `frases-nome.tsv`, em vozes fora do treino
  treino/{pos,neg}/     os clipes de treino
  tracos/               o que a rede aprende a olhar
"""

from __future__ import annotations

import sys
import wave
import zlib
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
sys.path[:0] = [str(RAIZ / "src"), str(AQUI)]

from roboteye.hearing.microfone import TAXA  # noqa: E402
from roboteye.hearing.nomeSom import MEL, QUADROS, TRACOS  # noqa: E402
from roboteye.hearing.zumbido import FiltroDeRede  # noqa: E402

EXTRATORES = RAIZ / "models/escuta/nome"

#: nome -> (sinal-ruído em dB ou nível da voz em dBFS, longe, com zumbido da rede)
CENAS = {
    "limpo": (None, False, False),
    "perto-15": (15, False, False),
    "perto-5": (5, False, False),
    "longe-10": (10, True, False),
    "longe-5": (5, True, False),
    "longe-0": (0, True, False),
    # zumbido a -6 dBFS e chiado a -62, como medido no robô
    "rede-voz-20": (-20, False, True),
    "rede-voz-30": (-30, False, True),
    "rede-voz-40": (-40, False, True),
    "rede-longe-30": (-30, True, True),
}


def ler(caminho: Path) -> np.ndarray:
    with wave.open(str(caminho)) as w:
        assert w.getframerate() == TAXA and w.getnchannels() == 1, caminho
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def pcm(x: np.ndarray) -> bytes:
    return (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x**2)) + 1e-9)


def semente(*partes) -> int:
    return zlib.crc32("|".join(map(str, partes)).encode())


def comVoz(x: np.ndarray) -> tuple[int, int]:
    """Primeira e última amostra com voz (até 35 dB abaixo do pico)."""
    i = np.flatnonzero(np.abs(x) > np.abs(x).max() * 10 ** (-35 / 20))
    return int(i[0]), int(i[-1])


def filtrar(x: np.ndarray) -> np.ndarray:
    return FiltroDeRede(TAXA).aplicar(x.astype(np.float32))


def sala(x: np.ndarray, rng, rt60: float = 0.5, direto: float = 0.5) -> np.ndarray:
    """Longe: cauda de eco sintética sobre pouco som direto."""
    n = int(rt60 * TAXA)
    h = rng.standard_normal(n) * np.exp(-6.9 * np.arange(n) / TAXA / rt60)
    h[: int(0.004 * TAXA)] = 0
    h *= (1 - direto) ** 0.5 / np.sqrt((h**2).sum())
    h[0] = direto**0.5
    m = 1 << int(np.ceil(np.log2(len(x) + n)))
    eco = np.fft.irfft(np.fft.rfft(x, m) * np.fft.rfft(h, m), m)
    return eco[: len(x) + n].astype(np.float32)


def montar(fala, cena: str, ruido, sem: int, antes: float = 1.0, depois: float = 3.0):
    """(som como o detector recebe, fim da fala em segundos)."""
    nivel, longe, rede = CENAS[cena]
    rng = np.random.default_rng(sem)
    a, b = comVoz(fala)
    voz = 10 ** ((nivel if rede else -30) / 20)
    x = fala * (voz / rms(fala[a:b]))
    if longe:
        x = sala(x, rng)
        x *= voz / rms(x[a:b])
    y = np.concatenate([np.zeros(int(antes * TAXA)), x, np.zeros(int(depois * TAXA))])
    y = y.astype(np.float32)
    if rede or nivel is not None:
        r = np.tile(ruido, 1 + len(y) // len(ruido))
        r = np.roll(r, -int(rng.integers(len(ruido))))[: len(y)]
        alvo = 10 ** (-62 / 20) if rede else rms(filtrar(x)) / 10 ** (nivel / 20)
        y = y + r * (alvo / rms(filtrar(r)))
    if rede:
        t = 2 * np.pi * np.arange(len(y)) / TAXA
        um = 0.8**0.5 * np.sin(60 * t + rng.random() * 6)
        dois = 0.2**0.5 * np.sin(120 * t + rng.random() * 6)
        y = y + 10 ** (-6 / 20) * 2**0.5 * (um + dois)
    return filtrar(np.clip(y, -1, 1)), antes + b / TAXA


class Extrator:
    """O som inteiro de uma vez, para o treino. No robô é aos poucos: `SomDoNome`."""

    def __init__(self, pasta: Path) -> None:
        import onnxruntime

        o = onnxruntime.SessionOptions()
        o.intra_op_num_threads = o.inter_op_num_threads = 1
        self.mel = onnxruntime.InferenceSession(str(pasta / MEL), o)
        self.tracos = onnxruntime.InferenceSession(str(pasta / TRACOS), o)

    def tudo(self, x: np.ndarray) -> np.ndarray:
        """Um traço (96 números) a cada 80 ms; ver `quando`."""
        som = (x * 32767).astype(np.float32)[None]
        q = self.mel.run(None, {"input": som})[0].reshape(-1, 32) / 10 + 2
        j = np.stack([q[i : i + QUADROS] for i in range(0, len(q) - QUADROS + 1, 8)])[..., None]
        lotes = (j[i : i + 64] for i in range(0, len(j), 64))
        partes = [self.tracos.run(None, {"input_1": lote})[0] for lote in lotes]
        return np.concatenate(partes).reshape(-1, 96)


def quando(j):
    """Até que instante, em segundos, o traço `j` ouviu."""
    return (QUADROS + 8 * j) * 0.01 + 0.015
