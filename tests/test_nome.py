"""Chamar o nome faz a face virar na hora, sem esperar a frase fechar."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboteye.app import Application
from roboteye.config import HearingSettings
from roboteye.core.events import EventBus, ListeningChanged
from roboteye.hearing import voskEars
from roboteye.hearing.base import Transcricao
from roboteye.hearing.nome import NomeNoParcial
from roboteye.hearing.voskEars import VoskEars


class VoskFalso:
    """Reconhece um roteiro: cada bloco mostra um parcial ou fecha a frase."""

    def __init__(self, roteiro: list[tuple[str, str]]) -> None:
        self.roteiro = list(roteiro)
        self.texto = ""

    def AcceptWaveform(self, bloco: bytes) -> bool:
        tipo, self.texto = self.roteiro.pop(0)
        return tipo == "fim"

    def PartialResult(self) -> str:
        return json.dumps({"partial": self.texto})

    def Result(self) -> str:
        return json.dumps({"text": self.texto})


def ouvir(roteiro, **opcoes) -> tuple[list[str], VoskEars]:
    """O que aconteceu, na ordem: "nome" quando percebeu, e cada frase fechada."""
    ouvido = VoskEars(Path("modelo"), palavra="atlas", **opcoes)
    ordem: list[str] = []
    ouvido.aoOuvirONome(lambda: ordem.append("nome"))
    ouvido.aoSumirONome(lambda: ordem.append("sumiu"))
    for _ in roteiro:
        ouvido.blocos.put_nowait(b"")
    ouvido.blocos.put_nowait(None)
    ordem.extend(t.texto for t in anotando(ouvido.reconhecer(VoskFalso(roteiro)), ordem))
    return ordem, ouvido


def anotando(frases, ordem):
    for frase in frases:
        ordem.append(frase.texto)
    return ()


PERGUNTA = [
    ("parcial", ""),
    ("parcial", "atlas"),
    ("parcial", "atlas que"),
    ("parcial", "atlas que horas"),
    ("fim", "atlas que horas são"),
]


def testPedeOParcialACada90Ms() -> None:
    """Pedir a cada bloco custava CPU no Pi sem adiantar nada que se perceba."""
    pedidos: list[int] = []

    class Contando(VoskFalso):
        def PartialResult(self) -> str:
            pedidos.append(30 - len(self.roteiro))
            return super().PartialResult()

    ouvido = VoskEars(Path("modelo"), palavra="atlas")
    for _ in range(30):
        ouvido.blocos.put_nowait(b"")
    ouvido.blocos.put_nowait(None)
    list(ouvido.reconhecer(Contando([("parcial", "")] * 30)))
    assert pedidos == list(range(3, 31, 3))


class TestOuvido:
    @pytest.fixture(autouse=True)
    def parcialACadaBloco(self, monkeypatch) -> None:
        monkeypatch.setattr(voskEars, "PARCIAL_A_CADA", 1, raising=False)

    def testPercebeONomeAntesDeAFraseFecharEUmaVez(self) -> None:
        ordem, _ = ouvir(PERGUNTA)
        assert ordem == ["nome", "atlas que horas são"]

    def testCadaFraseValeDeNovo(self) -> None:
        ordem, _ = ouvir(PERGUNTA + PERGUNTA)
        assert ordem.count("nome") == 2

    def testNomeQueSomeNoFinalEAvisado(self) -> None:
        ordem, _ = ouvir([("parcial", "atlas"), ("fim", ""), *PERGUNTA])
        assert ordem == ["nome", "sumiu", "nome", "atlas que horas são"]

    def testSilencioSemNomeNaoAvisaNada(self) -> None:
        assert ouvir([("parcial", "um"), ("fim", "")])[0] == []

    def testMicrofoneQueCaiNoMeioTambemDesfaz(self) -> None:
        ouvido = VoskEars(Path("modelo"), palavra="atlas")
        ordem: list[str] = []
        ouvido.aoOuvirONome(lambda: ordem.append("nome"))
        ouvido.aoSumirONome(lambda: ordem.append("sumiu"))
        captura = SimpleNamespace(InputStream=lambda **_: contextlib.nullcontext())
        ouvido.prepararOOuvido = lambda: None  # type: ignore[method-assign]
        ouvido.blocos.put_nowait(b"")
        ouvido.blocos.put_nowait(None)
        vosk = VoskFalso([("parcial", "atlas")])
        assert list(ouvido.gravar(captura, 16000, 1, vosk, lambda *_: None)) == []
        assert ordem == ["nome", "sumiu"]

    def testPalavraParecidaNaoEONome(self) -> None:
        ordem, _ = ouvir([("parcial", "atlasão atrás"), ("fim", "atrás")])
        assert ordem == ["atrás"]

    def testPausadaNaoReageAoProprioNome(self) -> None:
        ouvido = VoskEars(Path("modelo"), palavra="atlas")
        chamadas: list[int] = []
        ouvido.aoOuvirONome(lambda: chamadas.append(1))
        ouvido.pausar()  # pausou com um bloco ainda na fila
        ouvido.blocos.put_nowait(b"")
        ouvido.blocos.put_nowait(None)
        list(ouvido.reconhecer(VoskFalso([("parcial", "eu sou a atlas")])))
        assert chamadas == []

    def testOutroDetectorEntraNoLugar(self) -> None:
        class NoSegundoBloco:
            n = 0

            def ouvir(self, bloco: bytes) -> bool:
                self.n += 1
                return self.n == 2

            def recomecar(self) -> None:
                self.n = 0

        ordem, _ = ouvir(
            [("parcial", ""), ("parcial", ""), ("fim", "oi")],
            criarDetector=lambda ouvido: NoSegundoBloco(),
        )
        assert ordem == ["nome", "oi"]

    def testSemNomeConfiguradoNaoProcura(self) -> None:
        assert not NomeNoParcial(lambda: "qualquer coisa", "").ouvir(b"")

    def testSabeQuandoHaFraseNoMeio(self) -> None:
        ouvido = VoskEars(Path("modelo"), palavra="atlas")
        ouvido.parcial = "que horas"
        assert ouvido.falando
        ouvido.fecharParcial()
        assert not ouvido.falando


class Ouvido:
    """Entrega um roteiro à aplicação: "nome" no meio, ou uma frase fechada."""

    name = "roteiro"

    def __init__(self, roteiro: list[str]) -> None:
        self.roteiro = roteiro
        self.falando = False

    def aoOuvirONome(self, callback) -> None:
        self.nome = callback

    def aoSumirONome(self, callback) -> None:
        self.sumiu = callback

    def escutar(self):
        for passo in self.roteiro:
            if passo == "NOME":
                self.nome()
            elif passo == "SUMIU":
                self.sumiu()
            else:
                yield Transcricao(texto=passo)


def conversar(roteiro: list[str], *, ocupada: bool = False, falandoAlgo: bool = False):
    bus = EventBus()
    ouvindo: list[bool] = []
    bus.subscribe(lambda e: ouvindo.append(e.active), eventType=ListeningChanged)
    perguntas: list[str] = []
    ditas: list[str] = []
    app = Application.__new__(Application)
    app.settings = SimpleNamespace(hearing=HearingSettings(wakeWord="atlas"))  # type: ignore[assignment]
    app.bus = bus
    app.ears = Ouvido(roteiro)  # type: ignore[assignment]
    app.ears.aoOuvirONome(app.aoOuvirONome)
    app.ears.aoSumirONome(app.aoSumirONome)
    app.assistant = SimpleNamespace(  # type: ignore[assignment]
        isBusy=ocupada, submit=perguntas.append, sayDirectly=ditas.append
    )
    app.speaker = SimpleNamespace(  # type: ignore[assignment]
        waitUntilIdle=lambda t: not falandoAlgo, sinalizar=lambda s: None
    )
    app.chamado = None
    app.conversa = None
    app.aviseiDoFim = False
    app.nomeNoMeio = False
    app.escutar()
    return ouvindo, perguntas, ditas, app


class TestAplicacao:
    def testViraNaHoraERespondeUmaVezSo(self) -> None:
        ouvindo, perguntas, *_ = conversar(["NOME", "atlas que horas são"])
        assert ouvindo == [True, False]
        assert perguntas == ["que horas são"]

    def testSoONomeAbreAJanelaSemSegundoSinal(self) -> None:
        ouvindo, perguntas, *_ = conversar(["NOME", "atlas", "que horas são"])
        assert ouvindo == [True, False], "o segundo aviso tocaria o sinal de novo"
        assert perguntas == ["que horas são"]

    def testSemDetectorContinuaComoAntes(self) -> None:
        ouvindo, perguntas, *_ = conversar(["atlas", "que horas são"])
        assert ouvindo == [True, False]
        assert perguntas == ["que horas são"]

    def testPedirDeNovoCancelaOOi(self) -> None:
        *_, ditas, app = conversar(["NOME", "atlas aí"])
        assert ditas == ["Não entendi. Pode repetir?"]
        assert app.chamado is None, "diria Oi? logo depois"

    def testOiNaoSaiPorCimaDaPropriaFala(self) -> None:
        *_, ditas, app = conversar([], falandoAlgo=True)
        app.dizerOi("Oi?")
        assert ditas == []

    def testNomeQueSomeDesfazAReacao(self) -> None:
        ouvindo, perguntas, _, app = conversar(["NOME", "SUMIU"])
        assert ouvindo == [True, False], "a face ficaria ouvindo"
        assert app.chamado is None, "diria Oi? para ninguém"
        assert app.nomeNoMeio is False
        assert perguntas == []

    def testNomeQueSomeNaoApagaUmChamadoDeVerdade(self) -> None:
        ouvindo, *_, app = conversar(["NOME", "atlas", "NOME", "SUMIU"])
        assert ouvindo[-1] is True and app.chamado is not None
        app.cancelarPergunta()

    def testPareciaONomeENaoEraAFaceVolta(self) -> None:
        ouvindo, perguntas, _, app = conversar(["NOME", "atrás da porta"])
        assert ouvindo == [True, False]
        assert perguntas == []
        assert app.chamado is None, "diria Oi? para ninguém"

    @pytest.mark.parametrize("estado", [{"ocupada": True}, {"falandoAlgo": True}])
    def testPensandoOuFalandoNaoSeInterrompe(self, estado) -> None:
        ouvindo, *_ = conversar(["NOME"], **estado)
        assert ouvindo == []

    def testOiNaoSaiPorCimaDeQuemAindaPergunta(self, monkeypatch) -> None:
        armados: list[float] = []
        timer = lambda prazo, f, args=(): SimpleNamespace(  # noqa: E731
            start=lambda: armados.append(prazo), cancel=lambda: None
        )
        monkeypatch.setattr(threading, "Timer", timer)
        *_, ditas, app = conversar([])
        app.ears.falando = True
        app.dizerOi("Oi?")
        assert ditas == [] and len(armados) == 1, "tenta de novo mais tarde"
        app.ears.falando = False
        app.dizerOi("Oi?")
        assert ditas == ["Oi?"]


def testAFabricaPassaONome(monkeypatch) -> None:
    from roboteye.hearing.factory import createEars

    monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
    ouvido = createEars(HearingSettings(enabled=True, backend="vosk", wakeWord="Atlas"))
    assert isinstance(ouvido, VoskEars)
    ouvido.parcial = "oi atlas"
    assert ouvido.detector.ouvir(b"")
