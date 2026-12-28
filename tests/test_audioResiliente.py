"""O áudio precisa voltar sozinho quando a placa some e reaparece.

Estes testes existem por um incidente real, e não por zelo genérico. No robô de
produção o `dmesg` registrou:

    usb 1-1: USB disconnect, device number 2
    usb 1-1: new full-speed USB device number 3 using xhci-hcd

A placa C-Media se desconectou e voltou com outro número. A partir dali, sem as
correções que estes testes protegem:

- **a voz sumia para sempre.** O `SoundDeviceSink` guardava o stream morto;
  `start()` via o formato igual e voltava sem reabrir, então toda fala seguinte
  falhava com `ALSA write failed (unrecoverable)`;
- **a escuta sumia para sempre, gastando um núcleo inteiro.** A captura era
  aberta uma vez só; o PortAudio ficava girando no `poll` do ALSA sobre um
  dispositivo que não existia mais — 105% de CPU medidos no robô, contra ~28%
  depois de reiniciar o serviço.

Nada aqui toca hardware: os dublês falham na hora escolhida.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
import types
from itertools import count
from pathlib import Path

import numpy as np
import pytest

from roboteye.core.events import ConexaoMudou, ErrorOccurred
from roboteye.hearing import microfone as micMod
from roboteye.hearing import voskEars as voskMod
from roboteye.hearing.microfone import BLOCO, Microfone
from roboteye.hearing.voskEars import VoskEars
from roboteye.speech import placas as placasMod
from roboteye.speech import player as playerMod
from roboteye.speech.base import AudioFormat, SemCaixa, SpeechError
from roboteye.speech.player import AplaySink, SoundDeviceSink
from roboteye.speech.speaker import Speaker

FORMATO = AudioFormat(sampleRate=22050, channels=1, sampleWidth=2)

#: Um relógio que só anda quando alguém olha.
relogio = count(0.0, 1.0).__next__


# ---------------------------------------------------------------------------
# Saída: a voz volta depois de o dispositivo falhar
# ---------------------------------------------------------------------------
class StreamFalso:
    """Um stream do sounddevice que morre quando mandarem."""

    def __init__(self, morto: bool = False) -> None:
        self.morto = morto
        self.escrito = bytearray()
        self.fechado = False

    def start(self) -> None:
        return None

    def write(self, audio: bytes) -> None:
        if self.morto:
            raise OSError("write failed (unrecoverable): No such device")
        self.escrito.extend(audio)

    def stop(self) -> None:
        return None

    def close(self) -> None:
        self.fechado = True


class TestSaidaVoltaSozinha:
    def sinkCom(self, streams: list[StreamFalso]) -> SoundDeviceSink:
        """Um sink cujo `start()` entrega os streams desta lista, em ordem."""
        sink = SoundDeviceSink()
        restantes = list(streams)

        def abrir(audioFormat: AudioFormat) -> None:
            if sink.stream is not None and sink.format == audioFormat:
                return
            sink.close()
            sink.stream = restantes.pop(0)
            sink.stream.start()
            sink.format = audioFormat

        sink.start = abrir  # type: ignore[method-assign]
        return sink

    def testOStreamMortoESoltoNoErro(self) -> None:
        morto = StreamFalso(morto=True)
        sink = self.sinkCom([morto, StreamFalso()])

        sink.start(FORMATO)
        with pytest.raises(SpeechError):
            sink.write(b"\x00\x00")

        # É este `close` que faz a diferença: sem ele o stream morto continuaria
        # guardado e o `start()` seguinte não reabriria nada.
        assert morto.fechado
        assert sink.stream is None

    def testAFalaSeguinteReabreESai(self) -> None:
        vivo = StreamFalso()
        sink = self.sinkCom([StreamFalso(morto=True), vivo])

        sink.start(FORMATO)
        with pytest.raises(SpeechError):
            sink.write(b"\x00\x00")

        # O robô tenta falar de novo — e agora sai som.
        sink.start(FORMATO)
        sink.write(b"\x01\x02")
        assert bytes(vivo.escrito) == b"\x01\x02"

    def testOAplayMortoTambemESolto(self) -> None:
        sink = AplaySink()

        class ProcessoFalso:
            def __init__(self) -> None:
                self.stdin = self

            def write(self, audio: bytes) -> None:
                raise OSError("Broken pipe")

            def flush(self) -> None:
                raise OSError("Broken pipe")

            def close(self) -> None:
                return None

            def wait(self, timeout: float | None = None) -> int:
                return 0

        sink.process = ProcessoFalso()  # type: ignore[assignment]
        sink.format = FORMATO

        with pytest.raises(SpeechError):
            sink.write(b"\x00\x00")
        assert sink.process is None
        assert sink.format is None


# ---------------------------------------------------------------------------
# Entrada: a escuta percebe que o dispositivo emudeceu
# ---------------------------------------------------------------------------
def bloco(volume: float = 0.001) -> np.ndarray:
    return np.full(BLOCO, volume, dtype=np.float32)


class TestEscutaPercebeODispositivoMudo:
    def testSilencioDeVerdadeNaoDisparaOAlarme(self, monkeypatch) -> None:
        """Sala quieta produz bloco. Só a ausência de bloco é defeito."""
        monkeypatch.setattr(micMod, "SEM_AUDIO_S", 0.05)
        m = Microfone(limiar=0.02, silencioS=0.3, minimoS=0.15, maximoS=1.0)
        for _ in range(40):
            m.blocos.put_nowait(bloco())
        m.blocos.put_nowait(None)

        # Termina pelo `None` (fim de captura), sem levantar.
        assert list(m.cortarEmFrases()) == []

    def testFilaVaziaPorTempoDemaisEDispositivoMorto(self, monkeypatch) -> None:
        monkeypatch.setattr(micMod, "SEM_AUDIO_S", 0.05)
        m = Microfone(limiar=0.02)

        with pytest.raises(micMod.capturaParou):
            list(m.cortarEmFrases())

    def testEnquantoAAtlasFalaOSilencioEEsperado(self, monkeypatch) -> None:
        """Pausada, a captura não enfileira nada — e isso não é defeito."""
        monkeypatch.setattr(micMod, "SEM_AUDIO_S", 0.05)
        m = Microfone(limiar=0.02)
        m.pausar()

        # Roda o corte numa thread: pausado, ele deve ficar esperando em paz.
        erro: list[BaseException] = []

        def rodar() -> None:
            try:
                list(m.cortarEmFrases())
            except BaseException as exc:
                erro.append(exc)

        t = threading.Thread(target=rodar, daemon=True)
        t.start()
        t.join(timeout=1.0)
        m.fechar()
        t.join(timeout=2.0)

        assert not erro, f"acusou dispositivo morto durante uma fala: {erro}"

    def testReabreEVoltaAEntregarFrases(self, monkeypatch) -> None:
        """O contrato que importa: quem consome `frases()` nem percebe a queda."""
        monkeypatch.setattr(micMod, "SEM_AUDIO_S", 0.05)
        monkeypatch.setattr(micMod, "ESPERA_INICIAL_S", 0.01)
        monkeypatch.setattr(micMod, "ESPERA_MAXIMA_S", 0.01)
        # `frases()` importa o `sounddevice` antes de qualquer coisa, para
        # falhar cedo e com mensagem boa quando nao ha audio na maquina. Este
        # teste nao exercita a captura de verdade — ele substitui
        # `_uma_captura` —, mas passa por esse import: sem um substituto, o
        # teste so roda onde o extra `tts` estiver instalado, e a CI (que
        # instala so `[dev]`) fica vermelha.
        monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))

        m = Microfone(limiar=0.02, silencioS=0.3, minimoS=0.15, maximoS=1.0)
        aberturas: list[int] = []

        def capturaFalsa(sd):
            aberturas.append(1)
            if len(aberturas) == 1:
                # Primeira sessão: o dispositivo morre sem entregar nada.
                raise micMod._CapturaParou("a placa sumiu")
            # Segunda: entrega uma frase e encerra.
            for pedaco in [bloco()] * 3 + [bloco(0.2)] * 20 + [bloco()] * 15:
                m.blocos.put_nowait(pedaco)
            m.blocos.put_nowait(None)
            yield from m.cortarEmFrases()

        m.umaCaptura = capturaFalsa  # type: ignore[method-assign]

        frases = list(m.frases())
        assert len(aberturas) == 2, "não reabriu o dispositivo"
        assert len(frases) == 1, "a frase da segunda sessão não chegou a quem escuta"

    def testOQueSobrouDaSessaoMortaEDescartado(self, monkeypatch) -> None:
        """Resto de fila é pedaço de frase velha; colá-lo na próxima é pior que perdê-lo."""
        monkeypatch.setattr(micMod, "ESPERA_INICIAL_S", 0.01)
        monkeypatch.setattr(micMod, "ESPERA_MAXIMA_S", 0.01)

        m = Microfone(limiar=0.02)
        m.blocos.put_nowait(bloco(0.2))
        m.blocos.put_nowait(bloco(0.2))

        m.descartarPendentes()
        with pytest.raises(queue.Empty):
            m.blocos.get_nowait()


# ---------------------------------------------------------------------------
# C-14: o robô liga sem a placa de som, e ela chega depois
# ---------------------------------------------------------------------------
class SomFalso(types.ModuleType):
    """O `sounddevice` como ele é: a lista de placas só muda ao reiniciar."""

    def __init__(self) -> None:
        super().__init__("sounddevice")
        self.plugada = False
        self.listada = False
        #: A caixa de som, quando é outra placa que não a do microfone.
        self.caixa = self.caixaListada = True
        self.abertos = 0
        self.varreduras = 0
        self.iniciado = True
        #: Refizeram a lista com um stream aberto: no robô, derruba o processo.
        self.derrubado = False
        #: Alguém está com o microfone aberto, e não só negociando a taxa.
        self.capturando = threading.Event()
        #: Quantas vezes o PortAudio ainda vai recusar iniciar.
        self.recusas = 0
        #: Quantos blocos cada abertura entrega antes de a placa emudecer.
        self.blocosPorAbertura = 3
        som = self

        class Stream:
            def __init__(self, callback=None, blocksize=0, **kwargs) -> None:
                if not som.listada:
                    raise OSError("Sample format not supported")
                self.callback, self.tamanho = callback, blocksize
                self.escrito = bytearray()
                som.abertos += 1
                som.ultimo = self

            def __enter__(self):
                if self.callback:
                    som.capturando.set()
                for _ in range(som.blocosPorAbertura if self.callback else 0):
                    self.callback(np.zeros((self.tamanho, 1), dtype=np.float32), 0, None, None)
                return self

            def __exit__(self, *_) -> None:
                self.close()

            def start(self) -> None: ...

            def stop(self) -> None: ...

            def write(self, audio: bytes) -> None:
                self.escrito.extend(audio)

            def close(self) -> None:
                som.abertos -= 1

        class Saida(Stream):
            def __init__(self, **kwargs) -> None:
                if not som.caixaListada:
                    raise OSError("Error querying device -1")
                super().__init__(**kwargs)

        self.InputStream, self.RawOutputStream = Stream, Saida

    def _terminate(self) -> None:
        self.derrubado = self.derrubado or self.abertos > 0
        if not self.iniciado:
            raise OSError("PortAudio not initialized")
        self.iniciado = False

    def _initialize(self) -> None:
        if self.recusas:
            self.recusas -= 1
            raise OSError("Error initializing PortAudio")
        self.iniciado = True
        self.varreduras += 1
        self.listada, self.caixaListada = self.plugada, self.caixa


@pytest.fixture
def som(monkeypatch) -> SomFalso:
    falso = SomFalso()
    instalar(monkeypatch, falso, lambda: (str((falso.plugada, falso.caixa)),))
    return falso


def instalar(monkeypatch, falso: types.ModuleType, retrato) -> None:
    monkeypatch.setitem(sys.modules, "sounddevice", falso)
    monkeypatch.setattr(placasMod, "retrato", retrato)
    novas = placasMod.Placas()
    for modulo in (placasMod, micMod, voskMod, playerMod):
        monkeypatch.setattr(modulo, "placas", novas)


def anotarEsperas(monkeypatch, insistencia, aoEsperar) -> list[float]:
    """Anota cada espera decidida, na hora em que ela e decidida."""
    esperas: list[float] = []
    caiu = insistencia.caiu

    def anotando(motivo: str, **kwargs) -> float:
        esperas.append(caiu(motivo, **kwargs))
        aoEsperar(esperas)
        return esperas[-1]

    monkeypatch.setattr(insistencia, "caiu", anotando)
    return esperas


def voskComRelogio(monkeypatch, aoEsperar) -> tuple[VoskEars, list[float]]:
    """Um ouvido cujo relógio não corre: cada espera só é anotada."""
    vosk = types.ModuleType("vosk")
    vosk.KaldiRecognizer = lambda modelo, taxa: types.SimpleNamespace(  # type: ignore[attr-defined]
        AcceptWaveform=lambda bloco: False, PartialResult=lambda: '{"partial": ""}'
    )
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    monkeypatch.setattr(voskMod, "SEM_AUDIO_S", 0.0)
    ouvido = VoskEars(Path("modelo"))
    ouvido.model = object()  # type: ignore[assignment]
    esperas = anotarEsperas(monkeypatch, ouvido.insistencia, lambda e: aoEsperar(ouvido, e))
    monkeypatch.setattr(ouvido.fechado, "wait", lambda segundos: ouvido.fechado.is_set())
    return ouvido, esperas


@pytest.fixture(params=["vosk", "whisper"])
def escutando(request, som, monkeypatch):
    """Um microfone aberto na thread dele, como no robô."""
    som.plugada = som.listada = True
    playerMod.placas.visto = placasMod.retrato()
    if request.param == "vosk":
        ouvido, _ = voskComRelogio(monkeypatch, lambda *_: None)
        monkeypatch.setattr(voskMod, "SEM_AUDIO_S", 60.0)
        captura, fechar = ouvido.escutar, ouvido.close
    else:
        ouvido = Microfone(limiar=0.02)
        monkeypatch.setattr(micMod, "SEM_AUDIO_S", 60.0)
        captura, fechar = ouvido.frases, ouvido.fechar
    fio = threading.Thread(target=lambda: list(captura()), daemon=True)
    fio.start()
    assert som.capturando.wait(5)
    yield ouvido
    fechar()
    fio.join(5)
    assert not fio.is_alive()


class TestPlacaQueChegaDepois:
    def testAEscutaVoltaSozinhaSemEncherOLog(self, som, monkeypatch, caplog) -> None:
        def aoEsperar(ouvido: VoskEars, esperas: list[float]) -> None:
            if len(esperas) == 40:
                som.plugada = True
            if len(esperas) == 41:
                ouvido.close()

        ouvido, esperas = voskComRelogio(monkeypatch, aoEsperar)
        avisos: list[bool] = []
        ouvido.aoMudarMicrofone(avisos.append)
        with caplog.at_level("INFO"):
            list(ouvido.escutar())

        assert esperas[:6] == [1.0, 2.0, 4.0, 8.0, 15.0, 15.0]
        assert avisos == [False, True], "a face avisa uma vez, não a cada tentativa"
        linhas = [r.getMessage() for r in caplog.records]
        assert sum("sigo tentando" in linha for linha in linhas) == 2, linhas
        assert sum("o microfone voltou" in linha for linha in linhas) == 1, linhas

    def testDepoisDeDarCertoAEsperaVoltaAUmSegundo(self, som, monkeypatch) -> None:
        """C-22: depois de algumas quedas, toda queda custava 15 s."""
        som.plugada = som.listada = True

        def aoEsperar(ouvido: VoskEars, esperas: list[float]) -> None:
            if len(esperas) == 6:
                ouvido.close()

        ouvido, esperas = voskComRelogio(monkeypatch, aoEsperar)
        list(ouvido.escutar())
        assert esperas == [1.0] * 6

    def testPlacaQueAbreEMorreNaoZeraAEspera(self, som, monkeypatch) -> None:
        som.plugada = som.listada = True
        som.blocosPorAbertura = 0

        def aoEsperar(ouvido: VoskEars, esperas: list[float]) -> None:
            if len(esperas) == 5:
                ouvido.close()

        ouvido, esperas = voskComRelogio(monkeypatch, aoEsperar)
        list(ouvido.escutar())
        assert esperas == [1.0, 2.0, 4.0, 8.0, 15.0]

    def testOMicrofoneDoWhisperTambemInsiste(self, som, monkeypatch) -> None:
        mic = Microfone(limiar=0.02)

        def aoEsperar(esperas: list[float]) -> None:
            som.plugada = len(esperas) >= 3
            if len(esperas) == 4:
                mic.fechar()

        esperas = anotarEsperas(monkeypatch, mic.insistencia, aoEsperar)
        relogioFalso = types.SimpleNamespace(sleep=lambda s: None, monotonic=relogio)
        monkeypatch.setattr(micMod, "time", relogioFalso)
        monkeypatch.setattr(micMod, "SEM_AUDIO_S", 0.0)
        assert list(mic.frases()) == []
        assert esperas == [1.0, 2.0, 4.0, 1.0]

    def testOVoskAvisaNaPrimeiraVezQueNaoAbre(self, som, monkeypatch) -> None:
        ouvido, esperas = voskComRelogio(monkeypatch, lambda ouvido, _: ouvido.close())
        avisos: list[bool] = []
        ouvido.aoMudarMicrofone(avisos.append)
        assert list(ouvido.escutar()) == []
        assert len(esperas) == 1
        assert avisos == [False]

    def testOWhisperAvisaNaPrimeiraVezQueNaoAbre(self, som, monkeypatch) -> None:
        """Não abrir já é falta de microfone: a tela não espera a segunda tentativa."""
        mic = Microfone(limiar=0.02)
        avisos: list[bool] = []
        mic.insistencia.aoMudar = avisos.append
        esperas = anotarEsperas(monkeypatch, mic.insistencia, lambda _: mic.fechar())
        assert list(mic.frases()) == []
        assert len(esperas) == 1
        assert avisos == [False]

    def testAVozVoltaNaFalaSeguinte(self, som) -> None:
        sink = SoundDeviceSink(None, resolver=lambda: 7)
        for _ in range(5):
            with pytest.raises(SpeechError):
                sink.start(FORMATO)

        som.plugada = True
        sink.start(FORMATO)
        sink.write(b"\x01\x02")
        assert bytes(som.ultimo.escrito) == b"\x01\x02"
        assert sink.device == 7, "o índice da placa é da lista antiga"

    def testOPortAudioQueFalhaAoIniciarNaoFicaMortoParaSempre(self, som) -> None:
        """Um `asound.conf` pela metade basta: falha uma vez, e depois está bom."""
        som.plugada, som.recusas = True, 1
        assert not playerMod.placas.refazer()

        assert playerMod.placas.refazer()
        SoundDeviceSink().start(FORMATO)

    def testAEscutaNaoRefazAListaComAVozTocando(self, som) -> None:
        som.plugada = som.listada = True
        sink = SoundDeviceSink()
        playerMod.placas.soltarVoz = sink.soltar
        sink.start(FORMATO)
        with sink.tocando:  # no meio de um `write`
            assert not playerMod.placas.refazer()
        assert not som.derrubado

        assert playerMod.placas.refazer(), "calada, ela solta a placa"
        sink.write(b"\x01\x02")
        assert bytes(som.ultimo.escrito) == b"\x01\x02", "e a reabre sozinha ao falar"

    def testAVozNaoRefazAListaComOMicrofoneAberto(self, som, escutando) -> None:
        assert not playerMod.placas.refazer()
        assert som.varreduras == 0
        assert not som.derrubado

    @pytest.mark.parametrize("falando", [False, True])
    def testACaixaPlugadaDepoisFalaComOMicrofoneAberto(self, som, escutando, falando) -> None:
        """Microfone em outra placa: ele nunca fecha, e a voz ficava muda."""
        som.caixaListada = False
        som.capturando.clear()
        if falando:
            escutando.pausar()  # é o que o robô faz enquanto fala
        sink = SoundDeviceSink()
        with pytest.raises(SpeechError):
            sink.start(FORMATO)

        assert som.capturando.wait(5), "a escuta não soltou o microfone, ou não o reabriu"
        sink.start(FORMATO)
        sink.write(b"\x01\x02")
        assert som.varreduras == 1
        assert not som.derrubado

    def testSemCaixaNenhumaOMicrofoneNaoFicaReabrindo(self, som, escutando, monkeypatch) -> None:
        som.caixa = som.caixaListada = False
        agora = [1000.0]
        playerMod.placas.mudouEm = agora[0]
        monkeypatch.setattr(placasMod, "time", types.SimpleNamespace(monotonic=lambda: agora[0]))
        for _ in range(60):  # dez minutos falando a cada 10 s
            som.capturando.clear()
            with pytest.raises(SpeechError):
                SoundDeviceSink().start(FORMATO)
            if playerMod.placas.pedido:
                assert som.capturando.wait(5)
            agora[0] += 10.0
        assert som.varreduras < 12

    def testSemMudancaNaoFicaRefazendoALista(self, som, monkeypatch) -> None:
        agora = [1000.0]
        playerMod.placas.mudouEm = agora[0]
        monkeypatch.setattr(placasMod, "time", types.SimpleNamespace(monotonic=lambda: agora[0]))
        for _ in range(240):  # uma hora de tentativas a cada 15 s
            playerMod.placas.refazer()
            agora[0] += 15.0
        assert som.varreduras < 20


class SomVivo(types.ModuleType):
    """Placas que entram e saem com o robô ligado, cada uma com o seu número."""

    def __init__(self) -> None:
        super().__init__("sounddevice")
        #: número -> o que a placa tem: "mic", "caixa" ou os dois.
        self.plugadas: dict[int, str] = {}
        self.listadas: dict[int, str] = {}
        self.varreduras = 0
        self.abertos = 0
        self.derrubado = False
        som = self

        class Stream:
            parte = "mic"

            def __init__(self, device=None, callback=None, blocksize=0, **kwargs) -> None:
                self.placa, self.callback, self.tamanho = device, callback, blocksize
                if self.parte not in som.listadas.get(device, "") or not self.viva():
                    raise OSError("Error querying device -1")
                self.fechado = threading.Event()
                som.abertos += 1

            def viva(self) -> bool:
                return self.parte in som.plugadas.get(self.placa, "")

            def __enter__(self):
                if self.callback:
                    threading.Thread(target=self.entregar, daemon=True).start()
                return self

            def __exit__(self, *_) -> None:
                self.close()

            def entregar(self) -> None:
                silencio = np.zeros((self.tamanho, 1), dtype=np.float32)
                while self.viva() and not self.fechado.wait(0.01):
                    self.callback(silencio, 0, None, None)

            def start(self) -> None: ...

            def stop(self) -> None: ...

            def write(self, audio: bytes) -> None:
                if not self.viva():
                    raise OSError("No such device")

            def close(self) -> None:
                self.fechado.set()
                som.abertos -= 1

        class Saida(Stream):
            parte = "caixa"

        self.InputStream, self.RawOutputStream = Stream, Saida

    def achar(self, parte: str) -> int | None:
        return next((n for n, tem in self.listadas.items() if parte in tem), None)

    def _terminate(self) -> None:
        self.derrubado = self.derrubado or self.abertos > 0

    def _initialize(self) -> None:
        self.varreduras += 1
        self.listadas = dict(self.plugadas)


class Robo:
    """A escuta e a voz juntas, como no robô, com o relógio vinte vezes mais rápido."""

    def __init__(self, monkeypatch, motor: str) -> None:
        self.som = SomVivo()
        instalar(monkeypatch, self.som, lambda: (str(self.som.plugadas),))
        monkeypatch.setattr(placasMod, "OLHAR_S", 0.05, raising=False)
        monkeypatch.setattr(micMod, "ESPERA_INICIAL_S", 0.05)
        monkeypatch.setattr(micMod, "ESPERA_MAXIMA_S", 60.0)
        for modulo in (micMod, voskMod):
            monkeypatch.setattr(modulo, "SEM_AUDIO_S", 0.15)

        self.sink = SoundDeviceSink(resolver=lambda: self.som.achar("caixa"))
        playerMod.placas.soltarVoz = self.sink.soltar
        if motor == "vosk":
            vosk = types.ModuleType("vosk")
            vosk.KaldiRecognizer = lambda modelo, taxa: types.SimpleNamespace(  # type: ignore[attr-defined]
                AcceptWaveform=lambda bloco: False, PartialResult=lambda: '{"partial": ""}'
            )
            monkeypatch.setitem(sys.modules, "vosk", vosk)
            self.ouvido = VoskEars(Path("modelo"), resolver=lambda: self.som.achar("mic"))
            self.ouvido.model = object()  # type: ignore[assignment]
            captura, self.fechar = self.ouvido.escutar, self.ouvido.close
        else:
            self.ouvido = Microfone(limiar=0.02, resolver=lambda: self.som.achar("mic"))
            captura, self.fechar = self.ouvido.frases, self.ouvido.fechar
        self.avisos: list[bool] = []
        self.ouvido.insistencia.aoMudar = self.avisos.append
        self.fio = threading.Thread(target=lambda: list(captura()), daemon=True)
        self.fio.start()

    def escuta(self, prazo: float = 3.0) -> bool:
        """Se chega som novo do microfone dentro do prazo."""
        self.ouvido.insistencia.chegouAudio = False
        return self.ate(lambda: self.ouvido.insistencia.chegouAudio, prazo)

    def ate(self, pronto, prazo: float = 3.0) -> bool:
        fim = time.monotonic() + prazo
        while not pronto():
            if time.monotonic() > fim:
                return False
            time.sleep(0.01)
        return True


@pytest.fixture(params=["vosk", "whisper"])
def robo(request, monkeypatch):
    robo = Robo(monkeypatch, request.param)
    yield robo
    robo.fechar()
    robo.fio.join(5)
    assert not robo.fio.is_alive()
    assert not robo.som.derrubado, "refizeram a lista com som aberto"


class TestPlugarComORoboLigado:
    """O dono pluga e pronto: ninguém fala, ninguém reinicia."""

    @pytest.mark.parametrize("placa", ["mic", "mic e caixa"])
    def testLigaSemNadaEPlugaDepois(self, robo, placa) -> None:
        # Tempo de sobra para a espera entre tentativas crescer.
        assert not robo.escuta(prazo=1.8)
        robo.som.plugadas[2] = placa
        assert robo.escuta(prazo=0.6)

    def testSoACaixaFalaNaPrimeiraFrase(self, robo) -> None:
        with pytest.raises(SpeechError):
            robo.sink.start(FORMATO)
        robo.som.plugadas[3] = "caixa"
        robo.sink.start(FORMATO)
        robo.sink.write(b"\x01\x02")

    def testCaixaPlugadaComOMicrofoneAbertoFalaNaPrimeiraFrase(self, robo) -> None:
        robo.som.plugadas[2] = "mic"
        assert robo.escuta()
        robo.som.plugadas[3] = "caixa"
        assert robo.ate(lambda: 3 in robo.som.listadas), "ninguém refez a lista"
        assert robo.escuta(), "o microfone não voltou"
        robo.sink.start(FORMATO)
        robo.sink.write(b"\x01\x02")

    @pytest.mark.parametrize("numero", [2, 5])
    def testTiraEPoeDeNovo(self, robo, numero) -> None:
        robo.som.plugadas[2] = "mic e caixa"
        assert robo.escuta()
        robo.sink.start(FORMATO)

        del robo.som.plugadas[2]
        time.sleep(1.9)
        robo.som.plugadas[numero] = "mic e caixa"
        assert robo.escuta(prazo=0.6)
        robo.sink.start(FORMATO)
        robo.sink.write(b"\x01\x02")

    def testParadoNaoFicaRefazendoALista(self, robo) -> None:
        robo.som.plugadas[2] = "mic e caixa"
        assert robo.escuta()
        time.sleep(0.3)
        antes = robo.som.varreduras
        time.sleep(1.0)  # vinte olhadas
        assert robo.som.varreduras == antes


class TestDizOQueFaltaUmaVezEDizQueVoltou:
    def testMicrofone(self, robo) -> None:
        assert robo.ate(lambda: robo.avisos)
        time.sleep(0.5)
        assert robo.avisos == [False]
        robo.som.plugadas[2] = "mic"
        assert robo.ate(lambda: len(robo.avisos) == 2)
        del robo.som.plugadas[2]
        assert robo.ate(lambda: len(robo.avisos) == 3)
        assert robo.avisos == [False, True, False]

    def testMicrofoneQueSoEngasgouNaoViraAviso(self) -> None:
        insistencia = micMod.Insistencia()
        avisos: list[bool] = []
        insistencia.aoMudar = avisos.append
        insistencia.caiu("parou de entregar audio")
        insistencia.chegouAudio = True
        insistencia.conferir()
        assert avisos == []

    def testCaixaSemNinguemFalar(self, robo, engine, bus, recorder) -> None:
        robo.som.plugadas = {2: "mic", 3: "caixa"}
        assert robo.escuta()
        with Speaker(engine, robo.sink, bus) as speaker:
            playerMod.placas.aoMudar = speaker.conferirSaida
            conexoes = lambda: [e.ok for e in recorder.ofType(ConexaoMudou)]  # noqa: E731

            del robo.som.plugadas[3]
            assert robo.ate(lambda: conexoes() == [False])
            robo.som.plugadas[4] = "caixa"
            assert robo.ate(lambda: conexoes() == [False, True])

            time.sleep(0.5)
            assert conexoes() == [False, True]
            assert engine.spoken == [], "conferir a caixa não é falar"
            assert recorder.ofType(ErrorOccurred) == []

    def testCadaFraseSemCaixaNaoRepeteOAviso(self, makeSpeaker, sink, recorder, monkeypatch):
        def semPlaca(formato: AudioFormat) -> None:
            raise SemCaixa("PortAudio -9996")

        speaker = makeSpeaker()
        with monkeypatch.context() as m:
            m.setattr(sink, "start", semPlaca)
            for _ in range(4):
                speaker.say("oi")
                assert speaker.waitUntilIdle(5)
        assert [e.ok for e in recorder.ofType(ConexaoMudou)] == [False]
        assert recorder.ofType(ErrorOccurred) == []

        speaker.say("oi")
        assert speaker.waitUntilIdle(5)
        assert [e.ok for e in recorder.ofType(ConexaoMudou)] == [False, True]

    def testInterromperAFalaNaoPareceCaixaDesplugada(self, makeSpeaker, sink, recorder) -> None:
        speaker = makeSpeaker()

        def cortada(audio: bytes) -> None:
            speaker.interrupt()
            raise SemCaixa("stream abortado no meio do bloco")

        sink.write = cortada
        speaker.say("oi")
        assert terminou(speaker)
        assert recorder.ofType(ConexaoMudou) == []


def terminou(speaker: Speaker) -> bool:
    """A thread do locutor terminou o que estava fazendo e segue viva."""
    speaker.queue.put(None)
    assert speaker.thread is not None
    speaker.thread.join(5)
    return not speaker.thread.is_alive()


def testOAcessoAosDispositivosContaComoMudanca(tmp_path, monkeypatch) -> None:
    """O udev libera a placa depois de ela aparecer, e a lista de antes não serve."""
    (tmp_path / "pcmC2D0c").touch()
    monkeypatch.setattr(placasMod, "DISPOSITIVOS", tmp_path, raising=False)
    # Trocado aqui, e nao com chmod: para o root todo arquivo abre.
    monkeypatch.setattr("os.access", lambda no, modo: False)
    antes = placasMod.retrato()
    monkeypatch.setattr("os.access", lambda no, modo: True)
    assert placasMod.retrato() != antes


class TestQuandoRefazerALista:
    @pytest.fixture
    def lista(self, som, monkeypatch) -> placasMod.Placas:
        monkeypatch.setattr(placasMod, "OLHAR_S", 0.0)
        return placasMod.placas

    def testSoDepoisDeDuasOlhadasIguais(self, som, lista) -> None:
        """Plugar muda várias coisas em sequência, e cada lista fecha o microfone."""
        som.plugada = True
        assert not lista.novidade()
        som.caixa = False
        assert not lista.novidade(), "ainda estava mudando"
        assert lista.novidade()

    def testComAEscutaPausadaNaoOlhaAsPlacas(self, som, lista) -> None:
        """Ela está falando: soltar o som agora cortaria a frase."""
        som.plugada = True
        assert not any(lista.chamando(olhar=False) for _ in range(3))
        assert [lista.chamando(olhar=True) for _ in range(2)] == [False, True]

    def testCadaMudancaAvisaUmaVezSo(self, som, lista) -> None:
        avisos: list[int] = []
        lista.aoMudar = lambda: avisos.append(1)
        som.plugada = True
        assert lista.refazer()
        assert lista.refazer(), "logo depois de uma mudança ele insiste"
        assert avisos == [1]


class TestAVozMudaNaoEncheOLog:
    def testAMesmaFalhaApareceUmaVez(self, makeSpeaker, sink, monkeypatch, caplog) -> None:
        def semPlaca(formato: AudioFormat) -> None:
            raise SpeechError("nao foi possivel abrir o dispositivo de audio")

        speaker = makeSpeaker()
        with caplog.at_level("INFO"):
            with monkeypatch.context() as m:
                m.setattr(sink, "start", semPlaca)
                for _ in range(4):
                    speaker.say("oi")
                    assert speaker.waitUntilIdle(5)
            speaker.say("oi")
            assert speaker.waitUntilIdle(5)
        linhas = [r.getMessage() for r in caplog.records]
        assert sum("falha ao falar" in linha for linha in linhas) == 1
        assert sum("a voz voltou" in linha for linha in linhas) == 1
