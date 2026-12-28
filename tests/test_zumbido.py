"""O zumbido da rede sai antes de o reconhecimento ouvir, e a voz fica."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from roboteye.hearing import microfone as micMod
from roboteye.hearing import zumbido
from roboteye.hearing.microfone import BLOCO, TAXA, Microfone
from roboteye.hearing.voskEars import VoskEars
from roboteye.hearing.zumbido import FiltroDeRede, VigiaDoZumbido


def tom(hz: float, db: float, segundos: float = 1.0) -> np.ndarray:
    """Uma senoide com esta potência média, em dBFS."""
    t = np.arange(int(segundos * TAXA)) / TAXA
    return (10 ** (db / 20) * np.sqrt(2) * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def passar(som: np.ndarray, filtro) -> np.ndarray:
    blocos = [filtro.aplicar(som[i : i + BLOCO]) for i in range(0, len(som) - BLOCO + 1, BLOCO)]
    return np.concatenate(blocos)


def nivel(som: np.ndarray) -> float:
    return zumbido.decibeis(float(np.mean(som.astype(np.float64) ** 2)))


def filtroDoRobo():
    return Microfone(limiar=0.02).filtro


@pytest.mark.parametrize("hz", [60, 120, 180])
def testZumbidoDoRoboSomeDebaixoDeVozBaixa(hz) -> None:
    """A -6 dBFS, como medido: tem de ficar bem abaixo de uma voz a -40."""
    assert nivel(passar(tom(hz, -6.0), filtroDoRobo())[TAXA // 4 :]) < -60.0


@pytest.mark.parametrize("hz", [400, 1000, 3000, 6000])
def testAVozPassaInteira(hz) -> None:
    assert nivel(passar(tom(hz, -30.0), filtroDoRobo())[TAXA // 4 :]) == pytest.approx(
        -30.0, abs=0.3
    )


def testNaoHaDegrauNaEmendaDosBlocos() -> None:
    som = np.random.default_rng(1).normal(0, 0.1, 10 * BLOCO).astype(np.float32)
    inteiro = FiltroDeRede(TAXA).aplicar(som)
    assert np.allclose(passar(som, FiltroDeRede(TAXA)), inteiro, atol=1e-5)


def testVoltarDaPausaNaoDaEstaloDeZumbido() -> None:
    """O filtro segue andando enquanto ela fala, senão a emenda vira um estalo."""
    ouvido = Microfone(limiar=0.02)
    entregues: list[np.ndarray] = []
    ouvido.blocos.put_nowait = entregues.append  # type: ignore[method-assign]
    som = tom(60, -6.0, 1.0)

    class Captura:
        def __init__(self, callback=None, **_) -> None:
            self.callback = callback

        def __enter__(self):
            for n, i in enumerate(range(0, len(som) - BLOCO, BLOCO)):
                ouvido.pausado = 8 <= n < 19  # para e volta em fases diferentes da onda
                if self.callback:
                    self.callback(som[i : i + BLOCO, None], BLOCO, None, None)
            ouvido.fechado = True
            return self

        def __exit__(self, *_) -> None: ...

    list(ouvido.umaCaptura(type("sd", (), {"InputStream": Captura})))
    assert max(nivel(bloco) for bloco in entregues[4:]) < -60.0


def testOVoskRecebeAVozSemOZumbido(monkeypatch) -> None:
    """O Vosk não passa pelo `Microfone`: o filtro dele é outro, e já faltou teste."""
    ouvido = VoskEars("modelo")
    ouvido.model = object()  # type: ignore[assignment]
    entregues: list = []  # o som, um `None` ao fechar e o silêncio de partida
    monkeypatch.setattr(ouvido.blocos, "put_nowait", entregues.append)
    reconhecedor = SimpleNamespace(AcceptWaveform=lambda bloco: False)
    vosk = SimpleNamespace(KaldiRecognizer=lambda *_: reconhecedor)
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    som = tom(60, -6.0) + tom(1000, -30.0)

    class Captura:
        def __init__(self, callback=None, **_) -> None:
            self.callback = callback

        def __enter__(self):
            if self.callback:
                for i in range(0, len(som) - BLOCO, BLOCO):
                    self.callback(som[i : i + BLOCO, None], BLOCO, None, None)
                ouvido.close()
            return self

        def __exit__(self, *_) -> None: ...

    list(ouvido.umaCaptura(SimpleNamespace(InputStream=Captura)))
    ouviu = np.frombuffer(b"".join(entregues[4 : entregues.index(None)]), dtype=np.int16) / 32768
    assert nivel(ouviu) == pytest.approx(-30.0, abs=0.5)


class TestVigia:
    def contar(self, vigia: VigiaDoZumbido, bruto: np.ndarray, limpo: np.ndarray, s: float) -> int:
        return sum(vigia.medir(bruto, limpo, TAXA) for _ in range(int(s * TAXA / BLOCO)))

    ZUM = tom(60, -6.0)[:BLOCO]
    NADA = tom(1000, -62.0)[:BLOCO]
    VOZ = tom(1000, -35.0)[:BLOCO]

    def testAvisaUmaVezEPoeONivelNoLog(self, caplog) -> None:
        vigia = VigiaDoZumbido()
        assert self.contar(vigia, self.ZUM, self.NADA, zumbido.SEM_VOZ_S - 5) == 0
        assert self.contar(vigia, self.ZUM, self.NADA, 600) == 1
        assert "-6 dBFS" in caplog.text and "-62" in caplog.text

    def testQuemFalaPertoZeraAConta(self) -> None:
        vigia = VigiaDoZumbido()
        for _ in range(10):
            assert self.contar(vigia, self.ZUM, self.NADA, zumbido.SEM_VOZ_S * 0.8) == 0
            self.contar(vigia, self.ZUM, self.VOZ, 0.1)

    def testSalaQuietaSemZumbidoNaoAvisa(self) -> None:
        assert self.contar(VigiaDoZumbido(), self.NADA, self.NADA, 600) == 0

    def testOMicrofoneAvisaQuemPediu(self, monkeypatch) -> None:
        monkeypatch.setattr(zumbido, "SEM_VOZ_S", 0.5)
        mic = Microfone(limiar=0.02)
        avisos: list[int] = []
        mic.aoTerZumbido = lambda: avisos.append(1)
        som = tom(60, -6.0, 2.0)

        class Captura:
            def __init__(self, callback=None, **_) -> None:
                self.callback = callback

            def __enter__(self):
                for i in range(0, len(som) - BLOCO, BLOCO):
                    if self.callback:
                        self.callback(som[i : i + BLOCO, None], BLOCO, None, None)
                mic.fechar()
                return self

            def __exit__(self, *_) -> None: ...

        sd = type("sd", (), {"InputStream": Captura})
        monkeypatch.setattr(micMod.placas, "pedido", False)
        list(mic.umaCaptura(sd))
        assert avisos == [1]
