"""Teste de integração da janela da face.

Roda o loop de verdade com o driver `dummy` do SDL, para pegar erros que só
aparecem com a janela montada (fonte, redimensionamento, reação a eventos).
"""

from __future__ import annotations

import os
import random
import re
import threading
import time

import pytest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

pytest.importorskip("pygame")

import pygame

from roboteye.config import FaceSettings
from roboteye.core.events import (
    AssistantReply,
    ConexaoMudou,
    ErrorOccurred,
    EventBus,
    ListeningChanged,
    Notice,
    Shutdown,
    SpeechFinished,
    SpeechStarted,
    ThinkingStarted,
    UserMessage,
)
from roboteye.face.animator import EyeAnimator
from roboteye.face.app import HINT_TEXT, MOVIMENTO_MINIMO, FaceApp
from roboteye.face.expressions import Expression


@pytest.fixture
def settings() -> FaceSettings:
    return FaceSettings(enabled=True, fullscreen=False, width=640, height=480, fps=60)


def rodarPor(face: FaceApp, segundos: float = 0.4) -> None:
    """Executa o loop da face por um instante e o encerra."""
    parar = threading.Timer(segundos, face.requestStop)
    parar.start()
    try:
        face.run()
    finally:
        parar.cancel()


def pararNaAbertura(face: FaceApp, bus: EventBus) -> None:
    """O pedido chega de outra thread enquanto a janela ainda abre."""
    abrir = face.createWindow

    def abrirEPedir() -> None:
        abrir()
        face.requestStop()

    face.createWindow = abrirEPedir


class TestFaceApp:
    @pytest.mark.parametrize(
        "pedir",
        [
            lambda face, bus: face.requestStop(),
            pararNaAbertura,
            lambda face, bus: face.quit(),
            lambda face, bus: bus.publish(Shutdown()),
        ],
        ids=["requestStop", "abrindoAJanela", "quit", "Shutdown"],
    )
    def testPedidoDeParadaAntesDoLacoVale(
        self, settings: FaceSettings, bus: EventBus, pedir
    ) -> None:
        """O pedido se perdia, e a face não encerrava nunca mais."""
        face = FaceApp(settings, bus)
        pedir(face, bus)
        # Noutra thread para o teste falhar, e não travar, se o pedido se perder.
        laco = threading.Thread(target=face.run, daemon=True)
        laco.start()
        laco.join(5)
        travou = laco.is_alive()
        face.requestStop()
        laco.join(5)
        assert not travou

    def testLoopRodaEEncerraLimpo(self, settings: FaceSettings, bus: EventBus) -> None:
        rodarPor(FaceApp(settings, bus))

    def testReageAosEventosDoSistema(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus)

        def publicar() -> None:
            time.sleep(0.05)
            bus.publish(UserMessage(text="olá"))
            bus.publish(ThinkingStarted())
            time.sleep(0.05)
            bus.publish(SpeechStarted(text="uma resposta qualquer"))
            time.sleep(0.05)
            bus.publish(SpeechFinished())
            bus.publish(AssistantReply(text="uma resposta qualquer"))

        threading.Thread(target=publicar, daemon=True).start()
        rodarPor(face, 0.4)

    @pytest.mark.parametrize(
        ("evento", "frase"),
        [
            (
                ErrorOccurred(message="[Errno 111] em 192.168.0.9:11434", source="llm"),
                "Não consegui responder agora",
            ),
            (ErrorOccurred(message="KeyError: 'x'", source="assistant"), None),
            (ErrorOccurred(message="PortAudio -9996", source="speech"), None),
            (ErrorOccurred(message="vosk ausente (rode: ./x.sh)", source="hearing"), None),
            (ErrorOccurred(message="Traceback"), None),
            (Notice(message="voz reserva (piper): edge", source="speech"), None),
        ],
        ids=["ia", "assistente", "voz", "escuta", "sem origem", "troca de voz"],
    )
    def testErroViraFraseSimplesENaoDeixaAFaceBrava(
        self, settings: FaceSettings, bus: EventBus, evento, frase
    ) -> None:
        face = FaceApp(settings, bus)
        face.apply(ThinkingStarted())
        humor = face.animator.mood
        face.apply(evento)

        assert face.animator.mood is humor
        assert face.caption, "ninguém ficou sabendo"
        assert not re.search(r"[\[\]():/_0-9]", face.caption), face.caption
        assert len(face.caption) <= 45
        if frase:
            assert face.caption == frase

    SEM_MIC = "Não consegui me conectar ao microfone"
    SEM_CAIXA = "Não consegui me conectar à caixa de som"

    @pytest.mark.parametrize(("parte", "frase"), [("microfone", SEM_MIC), ("caixa", SEM_CAIXA)])
    def testFaltaApareceESomeQuandoReconecta(self, settings, bus, parte, frase) -> None:
        face = FaceApp(settings, bus)
        humor = face.animator.mood
        face.apply(ConexaoMudou(parte, ok=False))
        assert face.caption == frase
        assert face.animator.mood is humor
        face.apply(ConexaoMudou(parte, ok=True))
        assert face.caption == ""

    def testFaltandoOsDoisUmaFraseSoESobraOQueAindaFalta(self, settings, bus) -> None:
        face = FaceApp(settings, bus)
        face.apply(ConexaoMudou("microfone", ok=False))
        face.apply(ConexaoMudou("caixa", ok=False))
        assert "microfone" in face.caption and "caixa" in face.caption
        face.apply(ConexaoMudou("microfone", ok=True))
        assert face.caption == self.SEM_CAIXA

    def testReconectarNaoApagaAResposta(self, settings, bus) -> None:
        face = FaceApp(settings, bus)
        face.apply(ConexaoMudou("caixa", ok=False))
        face.apply(AssistantReply(text="São 14 alunos."))
        face.apply(ConexaoMudou("caixa", ok=True))
        assert face.caption == "São 14 alunos."
        face.ageCaption(60.0)
        assert face.caption == "", "voltou, não há o que dizer depois"

    def testRespostaPorCimaDaFaltaNaoAEsconde(self, settings, bus) -> None:
        """Sem caixa, a frase e a resposta chegam no mesmo quadro."""
        face = FaceApp(settings, bus)
        face.apply(ConexaoMudou("caixa", ok=False))
        face.apply(AssistantReply(text="São 14 alunos."))
        assert face.caption == "São 14 alunos."
        face.ageCaption(60.0)
        assert face.caption == self.SEM_CAIXA
        face.ageCaption(60.0)
        assert face.caption == "", "uma vez basta"

    def testXingamentoDeixaBravaEATerceiraViraMonstro(
        self, settings: FaceSettings, bus: EventBus
    ) -> None:
        face = FaceApp(settings, bus)

        face.apply(UserMessage(text="você é burra"))
        assert face.animator.mood is Expression.ANGRY
        face.apply(SpeechStarted(text="Que bom!"))  # a fala não desfaz a braveza
        assert face.animator.currentExpression is Expression.ANGRY
        face.apply(UserMessage(text="cala a boca"))
        face.apply(UserMessage(text="sua idiota"))
        assert face.animator.mood is Expression.RAGE
        # Parou de xingar: a braveza passa, mas a magoa fica um tempo (o ânimo).
        face.apply(UserMessage(text="o que é um bit"))
        assert face.animator.mood is Expression.TIRED

    def testRiQuandoAPessoaRi(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus)
        face.apply(UserMessage(text="kkkkk você é engraçada"))
        assert face.animator.mood is Expression.LAUGH

    def testElogioSorriNaHora(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus)
        face.apply(UserMessage(text="você é muito inteligente atlas"))
        assert face.animator.mood is Expression.HAPPY

    def testPiadaSoRiNaGraca(self, settings: FaceSettings, bus: EventBus) -> None:
        """A pergunta da piada e seria; a cara ri junto com a risada."""
        face = FaceApp(settings, bus)
        face.apply(UserMessage(text="me conta uma piada"))
        face.apply(SpeechStarted(text="Por que o computador foi ao médico?"))
        assert face.animator.mood is Expression.NEUTRAL
        face.apply(SpeechStarted(text="Porque estava com vírus! Hahaha!"))
        assert face.animator.currentExpression is Expression.LAUGH

    def testBomHumorFicaDepoisDaConversa(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus)
        face.apply(UserMessage(text="kkkkk"))
        face.apply(SpeechStarted(text="Hahaha! É bom rir junto."))
        face.apply(UserMessage(text="o que é um bit"))
        assert face.animator.mood is Expression.HAPPY  # o riso deixou ela alegre

    def testFalaAlegreSorri(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus)

        face.apply(UserMessage(text="oi atlas"))
        face.apply(SpeechStarted(text="Oi! Que bom te ver."))
        assert face.animator.currentExpression is Expression.HAPPY

    def testEventoDeEncerramentoParaOLoop(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus)

        inicio = time.perf_counter()
        threading.Timer(0.1, lambda: bus.publish(Shutdown())).start()
        face.run()  # deve retornar sozinho, sem o timer de segurança

        assert time.perf_counter() - inicio < 5.0

    def testAjudaMostraATaxaDeQuadros(self, settings: FaceSettings, bus: EventBus) -> None:
        face = FaceApp(settings, bus, showHint=True)
        rodarPor(face, 0.5)  # tempo de sobra para o Clock formar a media

        assert face.hint().startswith(HINT_TEXT)
        assert face.hint().endswith("FPS")
        assert face.fps > 0.0

    def testAjudaNasceEscondida(self, settings: FaceSettings, bus: EventBus) -> None:
        # No robo exposto a linha de teclas era texto tecnico em cima da cara.
        face = FaceApp(settings, bus)
        rodarPor(face, 0.3)

        assert face.hint() == ""

    def testFaceEmTelaCheiaMonta(self, bus: EventBus) -> None:
        settings = FaceSettings(fullscreen=True, width=640, height=480, fps=60)
        rodarPor(FaceApp(settings, bus), 0.2)


class TestFaceParadaDesenhaMenos:
    """Parada, 30 desenhos por segundo saíam quase iguais: 22 a 26% de um núcleo do Pi."""

    QUADRO = 1.0 / 30.0

    @pytest.fixture
    def face(self, settings: FaceSettings, bus: EventBus):
        face = FaceApp(settings, bus)
        # Com semente: os sorteios do humor e do olhar mudam a conta de quadros.
        face.animator = EyeAnimator(rng=random.Random(7))
        face.createWindow()
        yield face
        pygame.quit()

    def passo(self, face: FaceApp) -> bool:
        """Um quadro do laço, sem a janela: devolve se ele seria desenhado."""
        face.handleBusEvents()
        face.ageCaption(self.QUADRO)
        return face.valeDesenhar(face.animator.update(self.QUADRO), self.QUADRO)

    def desenhos(self, face: FaceApp, segundos: float) -> float:
        quadros = round(segundos * 30)
        return sum(self.passo(face) for _ in range(quadros)) / segundos

    def testOciosaDesenhaMenosEDormindoMenosAinda(self, face: FaceApp) -> None:
        assert self.desenhos(face, 120) < 20
        face.animator.sleep()
        self.desenhos(face, 2)
        assert 1 <= self.desenhos(face, 60) < 8

    @pytest.mark.parametrize(
        "evento", [ThinkingStarted(), SpeechStarted(text="oi"), ListeningChanged(active=True)]
    )
    def testComAlgoAcontecendoDesenhaTodoQuadroNaHora(
        self, face: FaceApp, bus: EventBus, evento
    ) -> None:
        face.animator.sleep()
        self.desenhos(face, 5)
        bus.publish(evento)
        assert all(self.passo(face) for _ in range(60))

    def testAcordarApareceJaNoQuadroSeguinte(self, face: FaceApp, bus: EventBus) -> None:
        face.animator.sleep()
        self.desenhos(face, 5)
        bus.publish(UserMessage(text="olá"))
        assert any(self.passo(face) for _ in range(3))

    def testLegendaNovaDesenhaNaHora(self, face: FaceApp, bus: EventBus) -> None:
        face.animator.sleep()
        self.desenhos(face, 5)
        bus.publish(Notice(message="voz reserva", source="speech"))
        assert self.passo(face)

    def testOQueFicaNaTelaNuncaAtrasaMaisQueOLimite(self, face: FaceApp) -> None:
        """Nem piscada nem olhar podem sair picotados: só o parado é pulado."""
        assert face.renderer is not None
        for _ in range(30 * 60):
            face.handleBusEvents()
            frame = face.animator.update(self.QUADRO)
            face.valeDesenhar(frame, self.QUADRO)
            assert face.naTela is not None
            assert face.renderer.distance(frame, face.naTela[0]) < MOVIMENTO_MINIMO
