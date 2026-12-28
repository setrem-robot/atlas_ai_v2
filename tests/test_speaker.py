"""Testes do locutor assíncrono."""

from __future__ import annotations

import threading
import time

import pytest

from roboteye.core.events import ErrorOccurred, SpeechFinished, SpeechStarted
from roboteye.speech.base import AudioFormat, SpeechChunk, SpeechError
from roboteye.speech.speaker import MAX_BATCH_CHARS, Speaker, Utterance, antecipar, fatias

FORMATO = AudioFormat(sampleRate=22050, channels=1, sampleWidth=2)


class BrokenEngine:
    """Motor que sempre falha, para exercitar o tratamento de erro."""

    name = "broken"

    def synthesize(self, text: str):
        raise SpeechError("modelo ausente")
        yield  # pragma: no cover - torna a função um gerador

    def warmUp(self) -> None: ...

    def close(self) -> None: ...


class TestSpeaker:
    def testFalaOTextoEnfileirado(self, makeSpeaker, engine, sink) -> None:
        speaker = makeSpeaker()
        speaker.say("Olá, sujeito de testes.")

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == ["Olá, sujeito de testes."]
        assert len(sink.written) > 0

    def testPublicaInicioEFim(self, makeSpeaker, recorder) -> None:
        speaker = makeSpeaker()
        speaker.say("Uma frase qualquer.")
        speaker.endTurn()

        assert recorder.waitFor(SpeechFinished, timeout=5)
        assert len(recorder.ofType(SpeechStarted)) == 1
        assert len(recorder.ofType(SpeechFinished)) == 1

    def testTextoVazioEIgnorado(self, makeSpeaker, engine) -> None:
        speaker = makeSpeaker()
        speaker.say("   ")
        speaker.say("")

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == []

    def testMarkdownERemovidoAntesDeFalar(self, makeSpeaker, engine) -> None:
        speaker = makeSpeaker()
        speaker.say("**muito** importante")

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == ["muito importante"]

    def testFormatoDoAudioERepassadoASaida(self, makeSpeaker, sink) -> None:
        speaker = makeSpeaker()
        speaker.say("qualquer texto aqui")

        assert speaker.waitUntilIdle(timeout=5)
        assert sink.starts and sink.starts[0].sampleRate == 22050

    def testInterrupcaoDescartaAFila(self, makeSpeaker, engine, sink) -> None:
        # Sem iniciar a thread, nada é consumido: a fila fica inteira para descartar.
        speaker = makeSpeaker(start=False)
        speaker.say("primeira frase bem longa")
        speaker.say("segunda frase bem longa")
        speaker.interrupt()
        speaker.start()

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == [], "as frases descartadas não deveriam ser sintetizadas"
        assert sink.stops == 1

    def testFalasNovasAposInterrupcaoSaoAceitas(self, makeSpeaker, engine) -> None:
        speaker = makeSpeaker()
        speaker.interrupt()
        speaker.say("depois da interrupção")

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == ["depois da interrupção"]

    def testErroDeSinteseViraEvento(self, makeSpeaker, recorder) -> None:
        speaker = makeSpeaker(BrokenEngine())
        speaker.say("qualquer coisa")

        assert recorder.waitFor(ErrorOccurred, timeout=5)
        erros = recorder.ofType(ErrorOccurred)
        assert "modelo ausente" in erros[0].message

    def testErroNaoDerrubaAThread(self, makeSpeaker, recorder) -> None:
        """Depois de falhar, o locutor tem de continuar aceitando trabalho.

        Não se conta erros aqui: frases que já estão na fila são sintetizadas
        juntas, então duas frases podem render um erro só. O que importa é que a
        thread sobreviveu — provado por ela ainda reagir ao que vem depois.
        """
        speaker = makeSpeaker(BrokenEngine())
        speaker.say("primeira")
        speaker.say("segunda")
        assert speaker.waitUntilIdle(timeout=5)

        antes = len(recorder.ofType(ErrorOccurred))
        assert antes >= 1

        speaker.say("depois do erro")
        assert speaker.waitUntilIdle(timeout=5)

        assert len(recorder.ofType(ErrorOccurred)) > antes, "a thread morreu no primeiro erro"

    def testErroInesperadoNaFalaAdiantadaNaoDerrubaAThread(
        self, makeSpeaker, engine, recorder, monkeypatch
    ) -> None:
        """A frase adiantada quebra de novo, com algo que não é `SpeechError`."""
        normal = engine.synthesize

        def quebradico(text: str):
            if "quebra" in text:
                raise RuntimeError("bum")
            return normal(text)

        monkeypatch.setattr(engine, "synthesize", quebradico)
        speaker = makeSpeaker(start=False)
        speaker.pronto = (Utterance("quebra", speaker.state.generation), None)
        speaker.start()
        assert recorder.waitFor(ErrorOccurred, timeout=5)

        speaker.say("ainda falo")
        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == ["ainda falo"]

    # -- lote de frases ----------------------------------------------------
    def testFrasesQueJaChegaramSaoSintetizadasJuntas(self, makeSpeaker, engine) -> None:
        """Cada síntese cobra um custo fixo, e num motor de rede ele é uma ida
        e volta inteira — que vira silêncio entre uma frase e outra. Medindo com
        a voz online, o buraco passava de um segundo.

        Juntar o que já está na fila também soa melhor: o motor entoa a passagem
        de uma frase para a outra em vez de produzir duas leituras coladas.
        """
        speaker = makeSpeaker(start=False)
        speaker.say("Primeira frase.")
        speaker.say("Segunda frase.")
        speaker.start()

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == ["Primeira frase. Segunda frase."]

    def testFraseSozinhaNaoEsperaPorCompanhia(self, makeSpeaker, engine) -> None:
        """O lote leva só o que já chegou; nunca segura a fala esperando mais.

        É o que preserva o motivo de cortar em frases: começar a falar antes de
        o modelo terminar de escrever.
        """
        speaker = makeSpeaker()
        speaker.start()
        speaker.say("Sozinha.")
        assert speaker.waitUntilIdle(timeout=5)

        speaker.say("Depois.")
        assert speaker.waitUntilIdle(timeout=5)

        assert engine.spoken == ["Sozinha.", "Depois."]

    def testSoAPrimeiraFraseDoTurnoNaoEsperaOLote(self, makeSpeaker, monkeypatch) -> None:
        """Esperar 0,25 s pela segunda atrasava o começo de toda resposta no Pi."""
        speaker = makeSpeaker(start=False)
        esperou: list[bool] = []
        batch = speaker.batch

        def anotando(first: Utterance, *, esperar: bool = True) -> Utterance:
            esperou.append(esperar)
            return batch(first, esperar=esperar)

        monkeypatch.setattr(speaker, "batch", anotando)
        monkeypatch.setattr(speaker, "adiantar", lambda geracao: None)
        speaker.start()
        for fim in (speaker.endTurn, speaker.interrupt, speaker.endTurn):
            speaker.say("Primeira.")
            assert speaker.waitUntilIdle(5)
            speaker.say("Segunda.")
            assert speaker.waitUntilIdle(5)
            fim()
            speaker.idle.clear()
            speaker.sinalizar(())  # so para o fim do turno ja ter passado
            assert speaker.waitUntilIdle(5)
        assert esperou == [False, True] * 3

    def testOLoteParaNoFimDoTurno(self, makeSpeaker, engine, recorder) -> None:
        """Duas respostas seguidas não podem virar uma fala só."""
        speaker = makeSpeaker()
        speaker.start()
        speaker.say("Resposta um.")
        speaker.endTurn()
        speaker.say("Resposta dois.")
        speaker.endTurn()

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken == ["Resposta um.", "Resposta dois."]
        assert len(recorder.ofType(SpeechFinished)) == 2

    def testOLoteNaoRessuscitaFalaInterrompida(self, makeSpeaker, engine) -> None:
        """Sobra de uma fala já descartada não pode entrar no lote da seguinte."""
        speaker = makeSpeaker()
        speaker.start()
        speaker.say("descartada")
        speaker.interrupt()
        speaker.say("a que vale")

        assert speaker.waitUntilIdle(timeout=5)
        assert "descartada" not in " ".join(engine.spoken)

    def testLoteRespeitaOTetoDeTamanho(self, makeSpeaker, engine) -> None:
        """Uma resposta longa não pode ser toda segurada até o fim da síntese."""
        speaker = makeSpeaker()
        speaker.start()
        for _ in range(12):
            speaker.say("Uma frase de tamanho razoavel para encher o lote.")

        assert speaker.waitUntilIdle(timeout=10)
        assert len(engine.spoken) > 1, "juntou tudo e atrasaria o inicio da fala"
        assert all(len(fala) <= MAX_BATCH_CHARS + 80 for fala in engine.spoken)


class TestAFraseInteiraNaoPrendeOLocutor:
    """O Piper devolve a frase toda num bloco, e escrevê-lo bloqueia até ela acabar."""

    FRASE = "uma frase de um segundo e pouco para caber em varias fatias" * 4

    def testAProximaESintetizadaEnquantoEstaToca(self, makeSpeaker, engine, sink) -> None:
        speaker = makeSpeaker(start=False)
        tocando: list[list[str]] = []

        def write(audio: bytes) -> None:
            tocando.append(list(engine.spoken))
            if len(tocando) == 1:
                speaker.say("a seguinte")  # o modelo a escreve no meio desta
            time.sleep(0.02)

        sink.write = write
        speaker.say(self.FRASE)
        speaker.start()
        assert speaker.waitUntilIdle(5)
        fatiasDaPrimeira = len(self.FRASE) * 100 // 2205
        assert "a seguinte" in tocando[fatiasDaPrimeira - 1], "só sintetizou no silêncio"

    def testInterromperParaNoMeioDaFrase(self, makeSpeaker, sink) -> None:
        speaker = makeSpeaker(start=False)
        escrito: list[int] = []

        def write(audio: bytes) -> None:
            escrito.append(len(audio))
            if len(escrito) == 2:
                speaker.interrupt()

        sink.write = write
        speaker.say(self.FRASE)
        speaker.start()
        assert speaker.waitUntilIdle(5)
        speaker.close()
        assert len(escrito) == 2

    def testAsFatiasSaoOAudioInteiroEmQuadrosInteiros(self) -> None:
        audio = bytes(range(256)) * 100
        for canais in (1, 2):
            formato = AudioFormat(sampleRate=22050, channels=canais, sampleWidth=2)
            partes = list(fatias(SpeechChunk(audio=audio, format=formato)))
            assert b"".join(partes) == audio
            assert all(len(p) % (2 * canais) == 0 for p in partes)


def testInterromperNaoLevaOSinalJunto(makeSpeaker, engine, sink) -> None:
    """Quem pergunta interrompe a fala: o "peguei sua pergunta" saía cortado sempre."""
    speaker = makeSpeaker(start=False)
    speaker.sinalizar((bloco(7),))
    speaker.interrupt()
    speaker.start()
    assert speaker.waitUntilIdle(5)
    assert bytes(sink.written) == bloco(7).audio

    speaker.say("esta sim é cortada")
    speaker.interrupt()
    assert speaker.waitUntilIdle(5)
    assert sink.stops == 1


def testFalaQueEntraJuntoComOSinalAindaECortada(makeSpeaker, engine) -> None:
    """A fala chega de outra thread bem quando o sinal olha se há silêncio."""
    speaker = makeSpeaker(start=False)
    falar = threading.Thread(target=speaker.say, args=("esta tem de ser cortada",))
    olhar = speaker.idle.is_set

    def olharDevagar() -> bool:
        calado = olhar()
        falar.start()
        falar.join(0.2)
        return calado

    speaker.idle.is_set = olharDevagar
    speaker.sinalizar((bloco(7),))
    speaker.idle.is_set = olhar
    falar.join()
    speaker.interrupt()
    speaker.start()
    speaker.endTurn()
    speaker.idle.clear()
    assert speaker.waitUntilIdle(5)
    assert engine.spoken == []


class TestOSilencioSoValeQuandoAcabou:
    """Quem anuncia silencio precisa olhar os TRES lugares onde uma fala espera.

    A fila nao e o unico: `_held` guarda o que saiu dela e ainda nao foi dito, e
    `_pronto` guarda o audio ja sintetizado da proxima frase. Anunciar silencio
    com qualquer um dos dois cheio faz a face parar de falar antes da voz.

    Esta classe existe por um defeito que se manifestava como teste instavel: o
    caminho da fala ja preparada terminava em `continue` e pulava o `finally`
    que anuncia o silencio. Quando a ULTIMA fala de uma resposta vinha pronta —
    o caso comum, porque a sintese se adianta —, o locutor a dizia e voltava a
    esperar na fila sem nunca ter anunciado nada. `wait_until_idle` esperava
    para sempre.
    """

    def testComAFilaVaziaENadaPendenteESilencio(self, makeSpeaker) -> None:
        speaker = makeSpeaker(start=False)
        speaker.idle.clear()

        speaker.anunciarSilencioSeAcabou()

        assert speaker.waitUntilIdle(timeout=0.1)
        assert not speaker.isSpeaking

    def testUmaFalaJaSintetizadaSeguraOSilencio(self, makeSpeaker) -> None:
        """`_pronto` e a proxima frase, com o audio na mao. Ainda ha o que dizer."""
        speaker = makeSpeaker(start=False)
        speaker.idle.clear()
        speaker.pronto = (Utterance("a proxima frase", 0), None)

        speaker.anunciarSilencioSeAcabou()

        assert not speaker.waitUntilIdle(timeout=0.1)

    def testUmaFalaRetidaSeguraOSilencio(self, makeSpeaker) -> None:
        """`_held` guarda o que ja saiu da fila e ainda nao foi dito."""
        speaker = makeSpeaker(start=False)
        speaker.idle.clear()
        speaker.held.append(Utterance("retida", 0))

        speaker.anunciarSilencioSeAcabou()

        assert not speaker.waitUntilIdle(timeout=0.1)

    def testAUltimaFalaVindoProntaAindaAnunciaSilencio(self, makeSpeaker, engine) -> None:
        """O defeito exato, forcado sem depender de temporizacao.

        `_pronto` e o primeiro lugar que o laco olha. Deixando uma fala ali
        antes de o locutor arrancar, ele passa obrigatoriamente pelo caminho da
        sintese adiantada — que era justamente o que voltava para a fila sem
        anunciar nada.

        Com o defeito este teste falha sempre; com a correcao passa sempre. A
        versao anterior dependia de sorte e reprovava um terco do tempo, que e a
        pior coisa que um teste pode fazer: acusar sem apontar nada.
        """
        speaker = makeSpeaker(start=False)
        speaker.idle.clear()
        speaker.pronto = (Utterance("ja sintetizada", speaker.state.generation), None)

        speaker.start()

        assert speaker.waitUntilIdle(timeout=5), "o locutor nunca anunciou silencio"
        assert not speaker.isSpeaking
        assert engine.spoken == ["ja sintetizada"]


def bloco(n: int) -> SpeechChunk:
    return SpeechChunk(audio=bytes([n, 0]), format=FORMATO)


class TestAntecipacao:
    """A sintese da proxima frase corre enquanto a atual ainda toca.

    Sem isso cada emenda entre frases virava um silencio do tamanho da sintese
    seguinte — a voz "travada" que se ouvia no Pi.
    """

    def testEntregaTudoNaOrdem(self) -> None:
        assert [b.audio[0] for b in antecipar(bloco(i) for i in range(6))] == list(range(6))

    def testSintetizaAFrenteDeQuemConsome(self) -> None:
        """Com o primeiro bloco na mao, os seguintes ja estao sendo produzidos."""
        produzidos: list[int] = []
        terceiro = threading.Event()

        def fonte():
            for i in range(3):
                produzidos.append(i)
                if i == 2:
                    terceiro.set()
                yield bloco(i)

        blocos = antecipar(fonte())
        next(blocos)
        # Ninguem pediu o segundo nem o terceiro; mesmo assim eles saem.
        assert terceiro.wait(timeout=2), "a sintese esperou o consumidor pedir"
        assert produzidos == [0, 1, 2]
        blocos.close()

    def testErroDaSinteseSobeParaQuemConsome(self) -> None:
        def fonte():
            yield bloco(0)
            raise SpeechError("modelo ausente")

        blocos = antecipar(fonte())
        assert next(blocos).audio[0] == 0
        with pytest.raises(SpeechError, match="modelo ausente"):
            next(blocos)

    def testFecharParaASintese(self) -> None:
        """Numa interrupcao, a thread de sintese desiste em vez de ir ate o fim."""
        produzidos: list[int] = []

        def infinita():
            i = 0
            while True:
                produzidos.append(i)
                yield bloco(i % 256)
                i += 1

        blocos = antecipar(infinita(), limite=2)
        next(blocos)
        blocos.close()
        time.sleep(0.3)
        parados = len(produzidos)
        time.sleep(0.3)
        assert len(produzidos) == parados, "a sintese continuou depois de fechada"
        assert parados <= 5

    def testInterrupcaoNoMeioDaFalaNaoTravaOLocutor(self, makeSpeaker, engine) -> None:
        speaker = makeSpeaker()
        speaker.say("uma fala qualquer que sera cortada")
        speaker.interrupt()
        speaker.say("a seguinte")

        assert speaker.waitUntilIdle(timeout=5)
        assert engine.spoken[-1] == "a seguinte"


class SaidaQueSegura:
    """Uma placa que so termina de tocar quando mandam, ou quando e cortada."""

    name = "segura"

    def __init__(self) -> None:
        self.tocando = threading.Event()
        self.cortada = threading.Event()

    def start(self, audioFormat) -> None: ...

    def write(self, audio: bytes) -> None:
        self.tocando.set()
        assert self.cortada.wait(5)

    def stop(self) -> None:
        self.cortada.set()

    def close(self) -> None: ...


class TestInterromperDevolveAEscuta:
    """C-02: quem reabre o microfone e o `SpeechFinished`."""

    def falando(self, engine, bus, *, respostaPronta: bool) -> Speaker:
        speaker = Speaker(engine, SaidaQueSegura(), bus)
        speaker.start()
        speaker.say("uma piada comprida")
        if respostaPronta:
            speaker.endTurn()
        assert speaker.sink.tocando.wait(5)
        return speaker

    def testRespostaProntaCortadaAnunciaOFim(self, engine, bus, recorder) -> None:
        speaker = self.falando(engine, bus, respostaPronta=True)
        speaker.interrupt()
        # Na hora, e antes de qualquer coisa que venha depois: numa pergunta
        # nova, o `ThinkingStarted` tem de encontrar o microfone ja devolvido.
        assert recorder.typeNames() == ["SpeechStarted", "SpeechFinished"]
        speaker.close()
        assert recorder.typeNames() == ["SpeechStarted", "SpeechFinished"], "uma vez so"

    def testComOModeloEscrevendoOFimVemDoAssistente(self, engine, bus, recorder) -> None:
        speaker = self.falando(engine, bus, respostaPronta=False)
        speaker.interrupt()
        assert recorder.ofType(SpeechFinished) == []
        speaker.endTurn()
        assert recorder.waitFor(SpeechFinished)
        speaker.close()

    def testFraseCortadaAntesDeComecarNaoFechaOMicrofone(self, engine, bus, recorder) -> None:
        """O locutor ja a tinha tirado da fila quando a interrupcao chegou."""
        speaker = Speaker(engine, SaidaQueSegura(), bus)
        velha = Utterance("tarde demais", speaker.state.generation)
        speaker.endTurn()
        speaker.interrupt()
        speaker.speak(velha)
        assert recorder.typeNames() == ["SpeechFinished"]

    def testPararSemNadaTocandoNaoAnunciaNada(self, engine, bus, recorder) -> None:
        Speaker(engine, SaidaQueSegura(), bus).interrupt()
        assert recorder.events == []


class TestSpeakerEncerramento:
    def testCloseLiberaRecursos(self, engine, sink, bus) -> None:
        speaker = Speaker(engine, sink, bus)
        speaker.start()
        speaker.close()

        assert engine.closed
        assert sink.closed

    def testInterromperParaASinteseAdiantada(self, sink, bus) -> None:
        """O locutor espera por ela: a pergunta nova aguardava a fala velha.

        E, ao fechar, uma sintese longa passava do prazo e a thread sobrava viva.
        """
        sintetizando = threading.Event()
        blocos: list[int] = []

        class MotorLento:
            name = "lento"

            def synthesize(self, text: str):
                for n in range(300):
                    blocos.append(n)
                    sintetizando.set()
                    time.sleep(0.01)
                    yield SpeechChunk(audio=b"\x00\x00" * 10, format=FORMATO)

            def warmUp(self) -> None: ...

            def close(self) -> None: ...

        speaker = Speaker(MotorLento(), sink, bus)
        speaker.held.append(Utterance("frase longa", 0))
        speaker.adiantar(0)
        assert sintetizando.wait(5)
        speaker.start()
        speaker.close()

        assert speaker.adiantando is not None
        assert not speaker.adiantando.is_alive()
        assert len(blocos) < 150, "sintetizou ate o fim uma fala que ninguem vai ouvir"

    def testCloseEIdempotente(self, engine, sink, bus) -> None:
        speaker = Speaker(engine, sink, bus)
        speaker.start()
        speaker.close()
        speaker.close()  # não deve levantar

    def testWarmUpDelegaAoMotor(self, engine, sink, bus) -> None:
        Speaker(engine, sink, bus).warmUp()
        assert engine.warmedUp


class TestRisada:
    """A voz nao sabe rir: "haha" vira som de riso, e o resto e falado."""

    def testRisadaNaoVaiParaAVoz(self, engine) -> None:
        from roboteye.speech.speaker import synthesizePolished

        blocos = list(synthesizePolished(engine, "Hahaha! Essa foi boa!"))
        assert engine.spoken == ["Essa foi boa!"]
        assert len(blocos) >= 2  # o riso e a fala

    def testRisadaSaiNoFormatoDaVoz(self, engine) -> None:
        """Outro formato obrigaria a placa a reabrir no meio da frase."""
        from roboteye.speech.speaker import synthesizePolished

        blocos = list(synthesizePolished(engine, "Hahaha! Essa foi boa!"))
        assert {b.format for b in blocos} == {blocos[-1].format}

    def testRisadaNoFimTocaDepoisDaFala(self, engine) -> None:
        from roboteye.speech import sinal
        from roboteye.speech.speaker import synthesizePolished

        blocos = list(synthesizePolished(engine, "Porque estava com vírus! Hahaha!"))
        assert blocos[-1].audio == sinal.risada(blocos[0].format)[0].audio

    def testSoRisadaAindaToca(self, engine) -> None:
        from roboteye.speech.speaker import synthesizePolished

        blocos = list(synthesizePolished(engine, "kkkkk"))
        assert engine.spoken == []
        assert blocos and any(blocos[0].audio)
