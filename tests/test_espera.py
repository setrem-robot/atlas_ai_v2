"""A resposta demorou: uma frase curta quebra o silêncio, e só nesse caso."""

from __future__ import annotations

import time
from itertools import pairwise

import pytest

from roboteye.core.events import SpeechFinished, SpeechStarted
from roboteye.speech import speaker as speakerMod
from roboteye.speech.base import AudioFormat, SpeechChunk, SpeechError
from roboteye.speech.espera import FRASES, FrasesDeEspera
from roboteye.speech.fallback import FallbackEngine
from roboteye.speech.speaker import Speaker

FORMATO = AudioFormat(sampleRate=1000)
PRAZO = 0.15


class Voz:
    """Cada frase vira um áudio que se reconhece: o próprio texto, repetido."""

    def __init__(self, name: str = "voz", demora: float = 0.0) -> None:
        self.name = name
        self.demora = demora
        self.fora = False
        self.sintetizadas: list[str] = []

    def warmUp(self) -> None: ...

    def close(self) -> None: ...

    def synthesize(self, text: str):
        if self.fora:
            raise SpeechError("sem rede")
        self.sintetizadas.append(text)
        time.sleep(self.demora)
        yield SpeechChunk(audio=b"\x01\x00" * 300, format=FORMATO)


class Placa:
    name = "placa"

    def __init__(self) -> None:
        self.sons: list[float] = []

    def start(self, formato) -> None: ...

    def write(self, audio: bytes) -> None:
        self.sons.append(time.monotonic())
        time.sleep(0.02)

    def stop(self) -> None: ...

    def close(self) -> None: ...


@pytest.fixture
def cena(bus, recorder, monkeypatch):
    monkeypatch.setattr(speakerMod, "ESPERA_S", PRAZO)
    voz, placa = Voz(), Placa()
    locutor = Speaker(voz, placa, bus, language="pt-BR")
    locutor.espera.trabalhar()
    voz.sintetizadas.clear()
    ditas: list[float] = []
    escolher = locutor.espera.escolher
    monkeypatch.setattr(
        locutor.espera, "escolher", lambda: ditas.append(time.monotonic()) or escolher()
    )
    locutor.start()
    yield locutor, voz, placa, ditas
    locutor.close()


def testDemorouDizUmaFraseUmaVezSo(cena, recorder) -> None:
    locutor, _, placa, ditas = cena
    inicio = time.monotonic()
    locutor.esperarResposta()
    time.sleep(PRAZO * 4)
    assert len(ditas) == 1
    assert PRAZO <= placa.sons[0] - inicio < PRAZO + 0.1
    assert recorder.ofType(SpeechStarted) == [], "a face sairia do pensando"


def testRespostaRapidaNaoTemFrase(cena) -> None:
    locutor, _, _, ditas = cena
    locutor.esperarResposta()
    locutor.say("Pronto.")
    locutor.endTurn()
    time.sleep(PRAZO * 2)
    assert ditas == []


def testVozQueDemoraASintetizarTambemContaComoEspera(cena) -> None:
    locutor, voz, _, ditas = cena
    voz.demora = PRAZO * 3
    locutor.esperarResposta()
    locutor.say("A resposta.")
    locutor.endTurn()
    time.sleep(PRAZO * 5)
    assert len(ditas) == 1


def testRespostaQueJaComecouNaoLevaAFraseNoMeio(cena, monkeypatch) -> None:
    """A voz trava entre um bloco e outro: "deixa eu ver" ali cortaria a resposta."""
    locutor, voz, placa, ditas = cena

    def aosPedacos(texto: str):
        bloco = SpeechChunk(audio=b"\x01\x00" * 300, format=FORMATO)
        yield bloco
        yield bloco  # o acabamento segura sempre o ultimo que chegou
        time.sleep(PRAZO * 2)
        yield bloco

    monkeypatch.setattr(voz, "synthesize", aosPedacos)
    locutor.esperarResposta()
    locutor.say("A resposta.")
    locutor.endTurn()
    assert locutor.waitUntilIdle(5)
    assert placa.sons and ditas == []


def testARespostaVemDepoisDaFraseEJaSintetizada(cena, recorder) -> None:
    locutor, voz, placa, ditas = cena
    locutor.esperarResposta()
    while not placa.sons:
        time.sleep(0.005)
    locutor.say("A resposta.")
    locutor.endTurn()
    assert recorder.waitFor(SpeechFinished)
    assert len(ditas) == 1
    assert voz.sintetizadas == ["A resposta."]
    assert [type(e).__name__ for e in recorder.events][-2:] == ["SpeechStarted", "SpeechFinished"]


def testInterromperOuFalharCancela(cena) -> None:
    locutor, _, _, ditas = cena
    for cancelar in (locutor.interrupt, locutor.desistirDaEspera):
        locutor.esperarResposta()
        cancelar()
        time.sleep(PRAZO * 2)
    assert ditas == []


def testEnquantoAFraseTocaOLocutorNaoEstaCalado(cena) -> None:
    """É por aí que um erro do modelo sabe que ainda não pode abrir o microfone."""
    locutor, _, placa, _ = cena
    locutor.esperarResposta()
    while not placa.sons:
        time.sleep(0.005)
    assert not locutor.waitUntilIdle(0)


def testDepoisDaFraseAindaSemRespostaOLocutorCala(cena) -> None:
    """Se o modelo falhar agora, o erro reabre o microfone na hora."""
    locutor, _, placa, _ = cena
    locutor.esperarResposta()
    while not placa.sons:
        time.sleep(0.005)
    assert locutor.waitUntilIdle(2)


def testFimDaRespostaVelhaNaoEncerraAEsperaDaNova(cena, recorder) -> None:
    """Pergunta nova pelo app enquanto ela pensa: a velha ainda termina de sair."""
    locutor, _, _, ditas = cena
    locutor.esperarResposta()  # a primeira pergunta
    locutor.interrupt()  # chega a segunda
    locutor.say("A resposta velha.")
    locutor.endTurn()
    locutor.esperarResposta()  # começa a pensar na segunda
    assert recorder.waitFor(SpeechFinished)
    assert ditas == []
    time.sleep(PRAZO * 2)
    assert len(ditas) == 1, "a espera da nova foi cancelada"
    locutor.say("A nova.")
    locutor.endTurn()
    assert locutor.waitUntilIdle(5)
    assert [e.pensando for e in recorder.ofType(SpeechFinished)] == [True, False]


def testPararEnquantoPensaNaNovaCancelaAEspera(cena, recorder) -> None:
    """O /parar cala tudo: "Hmm, deixa eu ver" depois dele parece desobediência."""
    locutor, _, _, ditas = cena
    locutor.esperarResposta()
    locutor.say("A resposta velha.")
    locutor.endTurn()
    locutor.esperarResposta()
    locutor.interrupt()
    assert [e.pensando for e in recorder.ofType(SpeechFinished)] == [False], "a face e o microfone"
    time.sleep(PRAZO * 2)
    assert ditas == []


def testNaoRepeteAAnterior() -> None:
    frases = FrasesDeEspera(Voz(), lambda voz, frase: voz.synthesize(frase))
    frases.trabalhar()
    ditas = []
    for _ in range(40):
        assert frases.escolher()
        ditas.append(frases.anterior)
    assert all(a != b for a, b in pairwise(ditas))
    assert set(ditas) == set(FRASES)


def testSemInternetFalaNaVozReserva() -> None:
    rede, local = Voz("rede"), Voz("local")
    motor = FallbackEngine(rede, local, cooldown=60)
    frases = FrasesDeEspera(motor, lambda voz, frase: voz.synthesize(frase))
    rede.fora = True
    frases.trabalhar()
    assert not frases.escolher(), "a voz em uso ainda é a de rede, e ela não tem frase"
    motor.block()
    assert frases.escolher() and frases.anterior in local.sintetizadas

    rede.fora = False
    motor.blockedUntil = 0.0
    frases.trabalhar()  # a rede voltou: completa o que faltava
    assert set(rede.sintetizadas) == set(FRASES)
    assert len(local.sintetizadas) == len(FRASES), "a reserva não se refaz"
