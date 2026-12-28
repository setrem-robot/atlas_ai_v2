"""O robô baixa o ganho do microfone quando a captura estoura, e só nesse caso.

O `amixer` daqui é um programa de mentira no PATH, que guarda o ganho num arquivo.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from roboteye.hearing import voskEars as voskMod
from roboteye.hearing.microfone import BLOCO, TAXA, Microfone
from roboteye.hearing.voskEars import VoskEars

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="ALSA, só Linux")

AMIXER = """#!/bin/bash
echo "$*" >> {pasta}/chamadas
[[ $4 == Mic ]] || exit 1
[[ $3 == sset ]] && echo $6 > {pasta}/ganho
echo "Simple mixer control 'Mic',0"
echo "  Limits: Playback 0 - 31 Capture 0 - 16"
echo "  Mono: Playback 23 [74%] [off] Capture $(cat {pasta}/ganho) [50%] [on]"
"""


class Placa:
    """A placa do microfone: o que `/proc` diz dela, e o ganho que ela tem."""

    def __init__(self, pasta: Path) -> None:
        self.pasta = pasta
        (pasta / "bin").mkdir()
        (pasta / "chamadas").touch()
        self.ganho = 13
        self.amixer(AMIXER.format(pasta=pasta))
        self.gravando(2)

    def amixer(self, corpo: str) -> None:
        (self.pasta / "bin/amixer").write_text(corpo)
        (self.pasta / "bin/amixer").chmod(0o755)

    def gravando(self, *placas: int) -> None:
        for n in range(4):
            estado = self.pasta / f"asound/card{n}/pcm0c/sub0/status"
            estado.parent.mkdir(parents=True, exist_ok=True)
            estado.write_text("state: RUNNING\n" if n in placas else "closed\n")

    @property
    def ganho(self) -> int:
        return int((self.pasta / "ganho").read_text())

    @ganho.setter
    def ganho(self, valor: int) -> None:
        (self.pasta / "ganho").write_text(str(valor))

    @property
    def chamadas(self) -> list[str]:
        return (self.pasta / "chamadas").read_text().splitlines()


@pytest.fixture
def placa(tmp_path: Path, monkeypatch, caplog) -> Placa:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setattr("roboteye.hearing.ganho.ASOUND", tmp_path / "asound", raising=False)
    return Placa(tmp_path)


def zumbido(pico: float, segundos: float) -> np.ndarray:
    """60 Hz como a placa entrega: o que passa de 1 fica cortado em 1."""
    t = np.arange(int(segundos * TAXA)) / TAXA
    return np.clip(pico * np.sin(2 * np.pi * 60 * t), -1, 1).astype(np.float32)


CORTADO = zumbido(1.5, 2.5)


def esperarOAmixer() -> None:
    for thread in threading.enumerate():
        if thread.name == "ganho-do-mic":
            thread.join(10)


class Ouvido:
    """Uma escuta de verdade, com a placa trocada por trechos de som."""

    def __init__(self, qual: str, monkeypatch) -> None:
        self.vosk = qual == "vosk"
        self.mic = VoskEars(Path("nenhum")) if self.vosk else Microfone(limiar=0.02)
        if self.vosk:
            falso = type("vosk", (), {"KaldiRecognizer": lambda *_: None})
            monkeypatch.setitem(sys.modules, "vosk", falso)
            monkeypatch.setattr(voskMod.VoskEars, "reconhecer", lambda *_: iter(()))
        else:
            monkeypatch.setattr(Microfone, "cortarEmFrases", lambda *_: iter(()))
        self.demora = 0.0

    def ouvir(self, *trechos: np.ndarray, falando: bool = False) -> None:
        """Uma captura inteira, que espera o `amixer` entre um trecho e outro."""
        dono = self

        class Captura:
            def __init__(self, callback=None, **_) -> None:
                self.callback = callback

            def __enter__(self):
                for som in trechos if self.callback else ():
                    dono.mic.pausar() if falando else dono.mic.retomar()
                    for i in range(0, len(som) - BLOCO + 1, BLOCO):
                        antes = time.monotonic()
                        self.callback(som[i : i + BLOCO, None], BLOCO, None, None)
                        dono.demora = max(dono.demora, time.monotonic() - antes)
                    esperarOAmixer()
                return self

            def __exit__(self, *_) -> None: ...

        list(self.mic.umaCaptura(type("sd", (), {"InputStream": Captura})))


@pytest.fixture(params=["vosk", "whisper"])
def ouvido(request, monkeypatch, placa) -> Ouvido:
    return Ouvido(request.param, monkeypatch)


def testEstourandoDesceUmDegrauNaPlacaDoMicrofone(ouvido, placa, caplog) -> None:
    ouvido.ouvir(CORTADO)
    assert placa.ganho == 12
    assert placa.chamadas == ["-c 2 sget Mic", "-c 2 sset Mic capture 12"]
    assert caplog.text.count("de 13 para 12") == 1


def testParaDeDescerQuandoParaDeEstourar(ouvido, placa) -> None:
    ouvido.ouvir(CORTADO, CORTADO, zumbido(0.7, 10), zumbido(0.7, 10))
    assert placa.ganho == 11


def comoNoRobo(ganho: int) -> np.ndarray:
    """O zumbido medido no robô: 1,5 dB por ponto, e o topo positivo em 0,94.

    Em 13 dá 6,6% acima de 0,90 e 19,4% abaixo de -0,90; em 8, pico de 0,58.
    """
    t = np.arange(int(2.1 * TAXA)) / TAXA
    onda = np.sin(2 * np.pi * 60 * t) + 0.55 * np.sin(2 * np.pi * 120 * t + 2.2)
    som = 0.383 * 10 ** (1.5 * (ganho - 8) / 20) * onda
    return np.clip(som, -1, 0.94).astype(np.float32)


@pytest.mark.parametrize("lado", [1, -1])
def testCorteAssimetricoDesceAteSobrarFolga(ouvido, placa, lado) -> None:
    """O lado positivo corta em 0,94, e contar só o 1,0 parava raspando nele."""
    for _ in range(8):
        ouvido.ouvir(lado * comoNoRobo(placa.ganho))
    assert placa.ganho == 9


def testNuncaPassaDoPisoNemRepeteOAviso(ouvido, placa, caplog) -> None:
    placa.ganho = 6
    ouvido.ouvir(*[CORTADO] * 6)
    ouvido.ouvir(CORTADO)  # o microfone reabriu, e nada mudou
    assert placa.ganho == 4
    assert caplog.text.count("piso") == 1


def testGanhoJaAbaixoDoPisoNaoSobe(ouvido, placa) -> None:
    placa.ganho = 1
    ouvido.ouvir(CORTADO)
    assert placa.ganho == 1


@pytest.mark.parametrize("grito", [0.3, 1.0, 1.7])
def testGritoCurtoNaoMexeNoGanho(ouvido, placa, grito) -> None:
    ouvido.ouvir(*[np.concatenate([zumbido(5, grito), zumbido(0.3, 1)])] * 5)
    assert placa.chamadas == []


def testAVozDaPropriaAtlasNaoConta(ouvido, placa) -> None:
    ouvido.ouvir(CORTADO, falando=True)
    assert placa.chamadas == []


def testOQueVeioAntesDeElaFalarNaoSomaComODepois(ouvido, placa) -> None:
    quase = zumbido(1.5, 1.6)
    ouvido.ouvir(quase)
    ouvido.ouvir(quase)
    assert placa.chamadas == []


def testSemAmixerDizUmaVezESegue(ouvido, placa, caplog) -> None:
    (placa.pasta / "bin/amixer").unlink()
    ouvido.ouvir(CORTADO, CORTADO, CORTADO)
    ouvido.ouvir(CORTADO)
    assert caplog.text.count("o ganho fica como esta") == 1


def testPlacaSemControleDizUmaVez(ouvido, placa, caplog) -> None:
    placa.amixer("#!/bin/bash\nexit 1\n")
    ouvido.ouvir(CORTADO, CORTADO)
    assert caplog.text.count("nao tem controle") == 1


def testPlacaQueNaoObedeceNaoViraLaco(ouvido, placa, caplog) -> None:
    placa.amixer(AMIXER.format(pasta=placa.pasta).replace("echo $6 >", ": $6 #"))
    ouvido.ouvir(*[CORTADO] * 4)
    assert len([c for c in placa.chamadas if "sset" in c]) == 1
    assert caplog.text.count("nao obedeceu") == 1


def testAmixerTravadoNaoSeguraOAudio(ouvido, placa, monkeypatch, caplog) -> None:
    monkeypatch.setattr("roboteye.hearing.ganho.AMIXER_S", 0.6, raising=False)
    placa.amixer("#!/bin/bash\nexec sleep 30\n")
    ouvido.ouvir(CORTADO, CORTADO)
    assert ouvido.demora < 0.3
    assert caplog.text.count("TimeoutExpired") == 1


def testRespostaQueNaoETextoDesisteUmaVez(ouvido, placa, caplog) -> None:
    placa.amixer(f"#!/bin/bash\necho x >> {placa.pasta}/chamadas\nprintf '\\xff\\xfe'\n")
    ouvido.ouvir(*[CORTADO] * 4)
    assert len(placa.chamadas) == 1
    assert caplog.text.count("o ganho fica como esta") == 1


@pytest.mark.parametrize(
    ("configurado", "sala", "esperado"),
    [(None, 0.01, 0.025), (None, 0.5, 0.2), (0.2, 0.01, 0.2)],
    ids=["sala mais baixa", "alguem falando nao sobe", "limiar da configuracao fica"],
)
def testGanhoQueDesceuRefazOLimiarDoWhisper(placa, configurado, sala, esperado) -> None:
    mic = Microfone(limiar=configurado)
    mic.limiar = 0.2  # medido com o ganho alto

    class Captura:
        def __init__(self, callback=None, **_) -> None:
            self.callback = callback

        def __enter__(self):
            mic.calibrar = False
            for i in range(0, len(CORTADO) - BLOCO, BLOCO):
                if self.callback:
                    self.callback(CORTADO[i : i + BLOCO, None], BLOCO, None, None)
            esperarOAmixer()
            mic.descartarPendentes()
            som = np.full(BLOCO, sala, dtype=np.float32)
            if self.callback:
                threading.Thread(target=self.entregar, args=(som,), daemon=True).start()
            return self

        def entregar(self, som) -> None:
            for _ in range(60):
                mic.blocos.put(som)
                time.sleep(0.005)
            mic.fechar()

        def __exit__(self, *_) -> None: ...

    list(mic.umaCaptura(type("sd", (), {"InputStream": Captura})))
    assert placa.ganho == 12
    assert mic.limiar == pytest.approx(esperado, abs=0.001)


@pytest.mark.parametrize("antes", [[], [0.03]], ids=["ela ja falava", "ela comeca na medicao"])
def testRespostaLongaNaoEstragaOLimiarDoWhisper(monkeypatch, antes) -> None:
    """O ganho desceu e ela falou mais de 20 s: o ruído da sala virava pergunta."""
    ELA_FALA = None
    roteiro = iter([*antes, *[ELA_FALA] * 50, *[0.03] * 500])
    mic = Microfone(limiar=None)
    mic.limiar = 0.2
    mic.ganhoBaixou()
    mic.pausado = not antes
    limiares: list[float] = []

    class Fila:
        def get(self, timeout=None):
            limiares.append(mic.limiar)
            nivel = next(roteiro, "fim")
            if nivel == "fim":
                mic.fechado = True
                return None
            mic.pausado = nivel is ELA_FALA
            if mic.pausado:
                raise queue.Empty
            return np.full(BLOCO, nivel, dtype=np.float32)

        def get_nowait(self):
            raise queue.Empty

    mic.blocos = Fila()  # type: ignore[assignment]
    relogio = type("time", (), {"sleep": lambda _: None, "monotonic": time.monotonic})
    monkeypatch.setattr("roboteye.hearing.microfone.time", relogio)
    monkeypatch.setattr("roboteye.hearing.microfone.placas.pedido", False)

    assert list(mic.cortarEmFrases()) == []
    assert min(limiares) == pytest.approx(0.075, abs=0.001)
    assert mic.limiar == pytest.approx(0.075, abs=0.001)


def testComDuasPlacasGravandoNaoMexeEmNenhuma(ouvido, placa, caplog) -> None:
    placa.gravando(0, 2)
    ouvido.ouvir(CORTADO)
    assert placa.chamadas == []
    assert caplog.text.count("nao sei qual placa") == 1


def testPlacaTrocadaRecomeca(ouvido, placa) -> None:
    placa.ganho = 4
    ouvido.ouvir(CORTADO)  # no piso: desistiu desta
    placa.gravando(3)
    placa.ganho = 13
    ouvido.ouvir(CORTADO)
    assert placa.chamadas[-1] == "-c 3 sset Mic capture 12"
