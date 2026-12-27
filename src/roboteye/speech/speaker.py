"""Locutor assincrono.

O `Speaker` roda em sua propria thread e consome uma fila de frases. Assim o LLM
continua gerando texto enquanto a frase anterior ainda esta tocando, e a face
continua animando a 60 FPS sem engasgar.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from roboteye.core.events import (
    ConexaoMudou,
    ErrorOccurred,
    EventBus,
    SpeechFinished,
    SpeechStarted,
)
from roboteye.core.frases import CAIXA
from roboteye.core.humor import trechosDaRisada
from roboteye.core.text import cleanForSpeech, truncate
from roboteye.loggingSetup import getLogger
from roboteye.speech import sinal
from roboteye.speech.base import AudioFormat, SemCaixa, SpeechChunk, SpeechError, TTSEngine
from roboteye.speech.envelope import SpeechEnvelope
from roboteye.speech.espera import ESPERA_S, FrasesDeEspera
from roboteye.speech.player import AudioSink
from roboteye.speech.polish import AudioPolish

logger = getLogger(__name__)

#: Teto de caracteres que o locutor junta numa sintese so.
#:
#: Existe para o caso de uma resposta longa: juntar tudo faria a fala demorar a
#: comecar, que e exatamente o problema que cortar em frases resolve. O valor da
#: folga para as duas ou tres frases de uma resposta falada normal.
MAX_BATCH_CHARS = 480

#: Quanto o locutor espera pela proxima frase antes de fechar o lote.
#:
#: Cortar em frases existe para comecar a falar antes de o modelo terminar. Mas
#: com o modelo numa placa de video as frases saem quase juntas — separadas por
#: fracoes de segundo —, e fechar o lote no instante exato em que a primeira
#: fica pronta desperdica isso: cada frase vira uma sintese, e cada sintese de
#: rede vira uma pausa audivel no meio da resposta.
#:
#: Um quarto de segundo e barato no comeco (ninguem percebe) e paga caro em
#: fluidez: duas frases numa sintese so sao lidas com a entoacao de quem fala,
#: com a pausa e a respiracao no lugar, em vez de duas leituras emendadas.
#:
#: Nao vale para a primeira frase do turno: no modelo do Pi a segunda nunca chega
#: nesse prazo, e ali ele so atrasava o comeco de toda resposta.
ESPERA_LOTE_S = 0.25

#: Quantos blocos de audio a sintese pode correr na frente do alto-falante.
#:
#: Um bloco do Piper e uma frase inteira, entao quatro ja cobrem a resposta
#: falada tipica com folga. O teto existe so para uma resposta longa nao virar
#: minutos de audio parados na memoria.
BLOCOS_ADIANTE = 4

#: De quanto em quanto audio a fala e entregue a placa.
#:
#: O Piper devolve a frase inteira num bloco, e escreve-lo de uma vez prendia o
#: locutor ate quase o fim dela: a frase seguinte, que chegou no meio, so
#: comecava a ser sintetizada no silencio depois.
FATIA_S = 0.1


def fatias(chunk: SpeechChunk) -> Iterator[bytes]:
    quadro = chunk.format.channels * chunk.format.sampleWidth
    passo = max(1, int(FATIA_S * chunk.format.sampleRate)) * quadro
    for inicio in range(0, len(chunk.audio), passo):
        yield chunk.audio[inicio : inicio + passo]


def antecipar(
    blocos: Iterable[SpeechChunk],
    *,
    limite: int = BLOCOS_ADIANTE,
    pegar: Callable[[queue.Queue], Any] = queue.Queue.get,
) -> Generator[SpeechChunk, None, None]:
    """Sintetiza numa thread propria enquanto o audio anterior toca.

    A sintese e preguicosa: sem isto, o bloco seguinte so comecava a ser
    sintetizado depois de o atual ser entregue a placa, e o buffer da placa
    cobre uns poucos centesimos de segundo. Cada emenda entre frases virava um
    silencio do tamanho da sintese da proxima — no Pi, meio segundo ou mais, e
    bem mais com o modelo de linguagem disputando a CPU. E o que se ouvia como
    voz "travada": a resposta parando no meio, em pausas irregulares.

    Erros da sintese atravessam a fila e sobem aqui, na thread de quem consome,
    como antes. Quem para de consumir (uma interrupcao) fecha o gerador, e a
    thread de sintese desiste na proxima entrega em vez de ficar presa na fila.
    """
    fila: queue.Queue[SpeechChunk | Exception | None] = queue.Queue(maxsize=limite)
    parar = threading.Event()

    def entregar(item: SpeechChunk | Exception | None) -> bool:
        while not parar.is_set():
            try:
                fila.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def produzir() -> None:
        try:
            for bloco in blocos:
                if not entregar(bloco):
                    return
        except Exception as exc:
            entregar(exc)
            return
        entregar(None)

    threading.Thread(target=produzir, name="speaker-sintese", daemon=True).start()
    try:
        while True:
            item = pegar(fila)
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        parar.set()


def synthesizePolished(
    engine: TTSEngine,
    text: str,
    *,
    language: str = "",
    polish: AudioPolish | None = None,
) -> Iterator[SpeechChunk]:
    """Texto cru em audio pronto para tocar.

    Reune os tres passos que sempre andam juntos: limpar e normalizar o texto,
    sintetizar, e dar o acabamento no audio. Existe como funcao — e nao so como
    parte do locutor — para que quem sintetiza fora dele (o comando `say`) ouca
    exatamente o mesmo resultado que o robo produz. Quando os dois caminhos eram
    separados, `say` pulava a normalizacao e o acabamento, e servia mal como
    ferramenta de conferencia justamente por isso.
    """
    acabamento = polish or AudioPolish()
    # A voz nao sabe rir: cada "haha" vira o som de riso, no formato da voz que
    # o cerca. Risada antes de qualquer voz espera o primeiro bloco dela para
    # saber o formato — so sobra no formato padrao se a fala for so risada.
    formato: AudioFormat | None = None
    risadasPendentes = 0
    for trecho, eRisada in trechosDaRisada(text):
        if eRisada:
            if formato is None:
                risadasPendentes += 1
            else:
                yield from sinal.risada(formato)
            continue

        cleaned = cleanForSpeech(trecho, language=language)
        if not cleaned:
            continue
        for chunk in acabamento.process(engine.synthesize(cleaned)):
            formato = chunk.format
            for _ in range(risadasPendentes):
                yield from sinal.risada(formato)
            risadasPendentes = 0
            yield chunk

    for _ in range(risadasPendentes):
        yield from sinal.risada(formato)


@dataclass(frozen=True, slots=True)
class Utterance:
    """Uma frase a ser falada, marcada com a geracao em que foi enfileirada."""

    text: str
    generation: int
    endOfTurn: bool = False
    #: A qual pergunta pertence o fim de turno. Ver `Speaker.turno`.
    turno: int = 0
    #: Audio ja pronto que **nao e fala**: o sinal de escuta. Passa pela mesma
    #: fila para o dispositivo de audio continuar tendo um dono so, mas nao
    #: publica `SpeechStarted` — e isso importa, porque quem escuta esse evento
    #: pausa o microfone, e um bipe que pausasse a escuta faria o robo ficar
    #: surdo justamente ao anunciar que esta ouvindo.
    sinal: tuple[SpeechChunk, ...] | None = None


@dataclass(slots=True)
class State:
    """Estado compartilhado entre a thread do locutor e quem o comanda."""

    generation: int = 0
    speaking: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


class Speaker:
    """Fala textos em segundo plano, publicando eventos de inicio e fim."""

    def __init__(
        self,
        engine: TTSEngine,
        sink: AudioSink,
        bus: EventBus,
        envelope: SpeechEnvelope | None = None,
        polish: AudioPolish | None = None,
        language: str = "",
    ) -> None:
        self.engine = engine
        self.sink = sink
        self.bus = bus
        #: Medidor lido pela face para animar a fala. Opcional: sem ele o
        #: locutor funciona igual, e a face cai no movimento sintetico.
        self.envelope = envelope
        #: Rampas nas pontas e respiro entre as frases.
        self.polish = polish or AudioPolish()
        #: Idioma da voz, que decide como numeros e abreviacoes sao lidos.
        self.language = language

        #: As frases de espera so existem em portugues.
        self.falaPortugues = language.lower().startswith("pt")

        self.queue: queue.Queue[Utterance | None] = queue.Queue()
        #: Item retirado da fila que nao coube no lote atual. So a thread do
        #: locutor mexe aqui, entao nao precisa de cadeado.
        #: Itens ja tirados da fila que ainda nao foram tratados. E uma FILA,
        #: nao uma pilha: o adiantamento pode devolver mais de um, e a ordem
        #: deles e a ordem da resposta.
        self.held: deque[Utterance | None] = deque()
        self.state = State()
        #: Se, desde o ultimo silencio, so entrou sinal, e nenhuma fala.
        self.soSinal = False
        #: Fins de turno pedidos e ainda nao anunciados. E o anuncio que reabre
        #: o microfone, entao nenhum pode se perder numa interrupcao.
        self.finsPendentes = 0
        #: Quantas perguntas ela ja comecou a pensar. O fim de turno que traz um
        #: numero antigo e o de uma resposta que outra pergunta ja atropelou.
        self.turno = 0
        self.turnoDoFim = 0
        #: Se a proxima fala e a primeira de uma resposta.
        self.comecoDoTurno = True
        #: Quando o silencio de quem espera a resposta fica longo demais. `None`:
        #: ninguem espera. Mexido sob `anuncio`.
        self.esperaAte: float | None = None
        self.espera = FrasesDeEspera(
            engine,
            lambda voz, frase: synthesizePolished(
                voz, frase, language=self.language, polish=self.polish
            ),
        )
        #: Um anuncio de cada vez: um `SpeechStarted` atrasado, da frase que
        #: acabou de ser cortada, fecharia o microfone de novo sem volta.
        self.anuncio = threading.RLock()
        self.idle = threading.Event()
        self.idle.set()
        self.thread: threading.Thread | None = None
        #: A proxima fala, ja sintetizada enquanto a atual tocava. Ver
        #: `_adiantar`: e o que tira o silencio de entre uma frase e outra.
        #: `None` no audio significa "a sintese adiantada falhou, sintetize
        #: normalmente". Escrito pela thread de adiantamento sob o mesmo lock
        #: do estado, lido so pela thread do locutor.
        self.pronto: tuple[Utterance, list[SpeechChunk] | None] | None = None
        self.adiantando: threading.Thread | None = None
        #: O ultimo erro logado. Sem placa de som, cada frase falha igual.
        self.ultimaFalha = ""
        #: Se a tela ja sabe que falta a caixa de som.
        self.semCaixa = False

    # -- ciclo de vida -----------------------------------------------------
    def start(self) -> None:
        """Inicia a thread do locutor. Idempotente."""
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self.run, name="speaker", daemon=True)
        self.thread.start()

    def warmUp(self) -> None:
        """Pre-carrega o modelo de voz para que a primeira fala nao gaste esse tempo."""
        self.engine.warmUp()
        self.prepararEspera()

    def prepararEspera(self) -> None:
        if self.falaPortugues:
            self.espera.preparar()

    @property
    def engineName(self) -> str:
        return self.engine.name

    def close(self, *, timeout: float = 5.0) -> None:
        """Encerra a thread e libera o dispositivo de audio."""
        if self.thread is None:
            return
        self.finsPendentes = 0  # encerrando, nao ha escuta a devolver
        self.interrupt()
        self.queue.put(None)
        self.thread.join(timeout=timeout)
        self.thread = None
        self.sink.close()
        self.engine.close()

    def __enter__(self) -> Speaker:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # -- comandos ----------------------------------------------------------
    def say(self, text: str) -> None:
        """Enfileira uma frase. Retorna imediatamente.

        Aqui o texto so perde marcacao e emojis. A normalizacao de numeros fica
        para a hora da sintese, de proposito: este texto tambem vira legenda na
        tela, e "15:30" se le melhor do que "quinze e trinta".
        """
        cleaned = cleanForSpeech(text)
        if not cleaned:
            return
        # Tudo sob o mesmo cadeado de `sinalizar`: um sinal que entrasse no meio
        # diria que nao ha fala na fila, e o `/parar` nao a cortaria.
        with self.state.lock:
            self.idle.clear()
            self.soSinal = False
            self.queue.put(Utterance(cleaned, self.state.generation))

    def sinalizar(self, chunks: tuple[SpeechChunk, ...]) -> None:
        """Toca um som curto que nao e fala (ver `speech/sinal.py`).

        Entra na fila como qualquer outra coisa — o dispositivo de audio tem um
        dono so, e furar isso seria pedir "Device unavailable" no pior momento.
        Na pratica a fila esta vazia quando isto e chamado: o robo nao esta
        falando enquanto escuta.
        """
        with self.state.lock:
            if self.idle.is_set():
                self.soSinal = True
            self.idle.clear()
            self.queue.put(Utterance("", self.state.generation, sinal=chunks))

    def esperarResposta(self) -> None:
        """Ela comecou a pensar: se o som demorar, uma frase curta quebra o silencio."""
        with self.anuncio:
            self.turno += 1
            self.armarEspera()
        self.sinalizar(())  # acorda o locutor, que esta parado na fila sem prazo

    def armarEspera(self) -> None:
        if self.falaPortugues:
            self.esperaAte = time.monotonic() + ESPERA_S

    def desistirDaEspera(self) -> None:
        """Nao ha mais resposta a esperar. Depois disto a frase nao comeca."""
        with self.anuncio:
            self.esperaAte = None

    def conferirSaida(self) -> None:
        """Toca um instante de silencio, so para saber se ha caixa de som.

        Chamado quando uma placa entra ou sai: sem isto, a tela so descobriria na
        proxima frase que a caixa sumiu, ou que voltou.
        """
        if self.thread is not None:
            self.sinalizar(sinal.mudo())

    def endTurn(self) -> None:
        """Marca o fim de uma resposta: dispara `SpeechFinished` apos a ultima frase."""
        with self.anuncio:
            with self.state.lock:
                generation = self.state.generation
            self.finsPendentes += 1
            self.turnoDoFim = self.turno
            self.queue.put(Utterance("", generation, endOfTurn=True, turno=self.turno))

    def interrupt(self) -> None:
        """Cala a boca agora: descarta a fila e corta o audio em reproducao.

        Se a resposta ja estava inteira na fila, o fim do turno foi embora com
        ela e e anunciado aqui. Se o modelo ainda escreve, quem marca o fim e o
        assistente, como sempre.
        """
        with self.anuncio:
            if self.soSinal and not self.finsPendentes:
                # Nada a cortar: quem pergunta interrompe a fala, e o
                # corte levava junto o "peguei sua pergunta", que nunca tocava.
                self.esperaAte = None
                return
            self.cortar()
            if self.finsPendentes:
                self.finsPendentes = 0
                pensando = self.turnoDoFim != self.turno
                if pensando:
                    self.armarEspera()
                    self.sinalizar(())  # acorda o locutor, para ele ver o prazo
                self.bus.publish(SpeechFinished(pensando=pensando))

    def cortar(self) -> None:
        with self.state.lock:
            self.state.generation += 1
        self.comecoDoTurno = True
        self.esperaAte = None

        # O que estava preparado era da fala que acabou de ser cortada.
        self.pronto = None

        drained = 0
        while True:
            try:
                item = self.queue.get_nowait()
            except queue.Empty:
                break
            if item is None:  # preserva o pedido de encerramento
                self.queue.put(None)
                break
            drained += 1

        try:
            self.sink.stop()
        except SpeechError:
            logger.debug("falha ao interromper a saida de audio", exc_info=True)

        if self.envelope is not None:
            # O audio em buffer foi descartado; o envelope que o descrevia
            # tambem precisa ir, senao a face continua falando sozinha.
            self.envelope.end()

        # Todo o trabalho pendente foi descartado e a fala em curso sera abortada
        # no proximo bloco de audio: quem esperava o silencio pode seguir.
        self.idle.set()

        if drained:
            logger.debug("fala interrompida (%d frases descartadas)", drained)

    def waitUntilIdle(self, timeout: float | None = None) -> bool:
        """Bloqueia ate a fila esvaziar. Retorna False se estourar o tempo."""
        return self.idle.wait(timeout)

    @property
    def isSpeaking(self) -> bool:
        with self.state.lock:
            return self.state.speaking

    # -- thread ------------------------------------------------------------
    def run(self) -> None:
        logger.debug("locutor iniciado (motor=%s, saida=%s)", self.engine.name, self.sink.name)
        while True:
            # Uma fala ja preparada vem antes de qualquer coisa nova: ela e
            # anterior na resposta. Tratar o proximo item da fila primeiro
            # faria, entre outras coisas, o fim de turno ser anunciado com uma
            # frase ainda por dizer — e a face pararia de falar antes da voz.
            preparada = self.tomarPreparada()
            # Um adiantamento em andamento é a próxima fala, na ordem — a frase
            # dele já saiu da fila. Esperá-lo aqui, antes de puxar qualquer outra
            # coisa, resolve dois defeitos de uma vez: puxar da fila uma frase
            # mais nova falaria fora de ordem (A, C, B), e cair no `get()` com o
            # áudio já pronto em `_pronto` deixaria a última frase presa até a
            # próxima interação enfileirar algo.
            if preparada is None and self.adiantando is not None and self.adiantando.is_alive():
                self.adiantando.join()
                preparada = self.tomarPreparada()
            if preparada is not None:
                lote, chunks = preparada
                try:
                    self.speak(lote, chunks)
                except SpeechError as exc:
                    self.falhou(exc, lote.generation)
                except Exception as exc:
                    # O adiantamento falhou e a frase foi sintetizada aqui de
                    # novo: sem este ramo, um erro que nao fosse `SpeechError`
                    # encerrava a thread, e o robo ficava mudo ate reiniciar.
                    logger.exception("erro inesperado no locutor")
                    self.bus.publish(ErrorOccurred(message=str(exc), source="speech"))
                finally:
                    # Este `finally` faltava, e o `continue` abaixo pulava o do
                    # outro caminho: quando a ULTIMA fala de uma resposta vinha
                    # pronta (o caso comum, porque a sintese se adianta), o
                    # locutor a dizia e voltava para o `get()` sem nunca ter
                    # anunciado silencio. `wait_until_idle` esperava para sempre
                    # e `is_speaking` ficava preso em True ate alguem enfileirar
                    # outra coisa.
                    self.anunciarSilencioSeAcabou()
                continue

            item = self.held.popleft() if self.held else self.proximo()
            if item is None:
                break

            try:
                if not self.isCurrent(item.generation):
                    continue  # sobra de uma fala interrompida
                if item.endOfTurn:
                    self.fecharTurno(item)
                    continue
                if item.sinal is not None:
                    self.tocarSinal(item.sinal)
                    continue
                self.speak(self.batch(item, esperar=not self.comecoDoTurno))
            except SpeechError as exc:
                self.falhou(exc, item.generation)
            except Exception as exc:
                logger.exception("erro inesperado no locutor")
                self.bus.publish(ErrorOccurred(message=str(exc), source="speech"))
            finally:
                self.anunciarSilencioSeAcabou()

        self.setSpeaking(False)
        self.idle.set()
        logger.debug("locutor encerrado")

    def falhou(self, exc: SpeechError, geracao: int) -> None:
        self.anotarFalha(exc)
        if not isinstance(exc, SemCaixa):
            self.bus.publish(ErrorOccurred(message=str(exc), source="speech"))
        # Interrompida no meio de um bloco, a placa tambem reclama, e esta la.
        elif not self.semCaixa and self.isCurrent(geracao):
            self.semCaixa = True
            self.bus.publish(ConexaoMudou(CAIXA, ok=False))

    def tocou(self) -> None:
        """Saiu som: se a voz tinha falhado, ela voltou."""
        if self.ultimaFalha:
            self.ultimaFalha = ""
            logger.info("a voz voltou")
        if self.semCaixa:
            self.semCaixa = False
            self.bus.publish(ConexaoMudou(CAIXA, ok=True))

    def anotarFalha(self, exc: SpeechError) -> None:
        """Poe a falha no log uma vez so, ate ela mudar ou a voz voltar."""
        nivel = logging.DEBUG if str(exc) == self.ultimaFalha else logging.ERROR
        logger.log(nivel, "falha ao falar: %s", exc)
        self.ultimaFalha = str(exc)

    def fecharTurno(self, item: Utterance) -> None:
        with self.anuncio:
            if not self.isCurrent(item.generation):
                return  # interrompido agora mesmo: `interrupt` ja anunciou
            self.finsPendentes = max(0, self.finsPendentes - 1)
            self.comecoDoTurno = True
            pensando = item.turno != self.turno
            self.esperaAte = None
            if pensando:
                # A resposta velha acabou agora: a espera pela nova recomeca.
                self.armarEspera()
            if self.envelope is not None:
                self.envelope.end()
            self.bus.publish(SpeechFinished(pensando=pensando))
        self.prepararEspera()

    def anunciarSilencioSeAcabou(self) -> None:
        """Marca o locutor como ocioso, se nao sobrou nada por dizer.

        `_held` e `_pronto` contam junto com a fila: os dois guardam falas ja
        tiradas dela e ainda nao ditas, e anunciar silencio com uma delas
        pendente faz a face parar de falar antes da voz.
        """
        if self.adiantando is not None and self.adiantando.is_alive():
            return  # a proxima fala esta sendo preparada, fora da fila
        with self.state.lock:
            if self.queue.empty() and not self.held and self.pronto is None:
                self.state.speaking = False
                self.idle.set()

    def tomarPreparada(self) -> tuple[Utterance, list[SpeechChunk] | None] | None:
        """A fala adiantada, se houver uma valida esperando."""
        with self.state.lock:
            preparada, self.pronto = self.pronto, None

        if preparada is None:
            return None
        if not self.isCurrent(preparada[0].generation):
            # Alguem interrompeu entre preparar e falar.
            logger.debug("audio adiantado descartado: a fala foi interrompida")
            return None
        return preparada

    def adiantar(self, geracao: int) -> None:
        """Sintetiza a proxima fala enquanto a atual ainda esta tocando.

        E daqui que vem o silencio entre uma frase e outra: ate agora a sintese
        da segunda so comecava depois de a primeira terminar de tocar, e num
        motor de rede isso e uma ida e volta inteira parada no meio da resposta.
        Medido no robo, com a resposta ja escrita pelo modelo: **8 segundos**
        entre o inicio de uma frase e o da seguinte, dos quais quatro eram
        silencio.

        Sintetizar adiantado troca esse silencio por trabalho feito em paralelo.
        So um item de cada vez: adiantar demais gastaria sintese que uma
        interrupcao jogaria fora, e prenderia memoria de audio sem necessidade.
        """
        if self.adiantando is not None and self.adiantando.is_alive():
            return
        with self.state.lock:
            if self.pronto is not None:
                return

        try:
            proximo = self.held.popleft() if self.held else self.queue.get_nowait()
        except queue.Empty:
            return

        # Sentinelas, fim de turno e sinais nao se sintetizam; voltam para o
        # laco. O sinal ja vem com o audio pronto: nao ha o que adiantar, e
        # manda-lo para o motor de voz sintetizaria um texto vazio.
        if (
            proximo is None
            or proximo.endOfTurn
            or proximo.sinal is not None
            or proximo.generation != geracao
        ):
            self.held.appendleft(proximo)
            return

        # `esperar=False`: este `_batch` roda na thread do locutor, entre duas
        # escritas de audio da fala atual. A espera de 0,25 s por mais uma frase
        # ali vira silencio no meio da fala — o engasgo que o adiantamento
        # existe para tirar. Aqui ele so junta o que ja esta na fila agora; o que
        # chegar depois sai como o proximo adiantamento, sem custo nenhum.
        lote = self.batch(proximo, esperar=False)

        def trabalhar() -> None:
            chunks: list[SpeechChunk] | None
            try:
                chunks = []
                for chunk in synthesizePolished(
                    self.engine,
                    lote.text,
                    language=self.language,
                    polish=self.polish,
                ):
                    # O locutor espera por esta thread: sintetizar ate o fim uma
                    # fala interrompida atrasava a resposta nova e o encerramento.
                    if not self.isCurrent(geracao):
                        return
                    chunks.append(chunk)
            except Exception as exc:
                # Falhar aqui nao pode calar o robo. A fala volta ao laco
                # principal sem audio, e ele a sintetiza do jeito de sempre —
                # com o tratamento de erro que sempre teve.
                logger.debug("adiantamento falhou (%s); segue pelo caminho normal", exc)
                chunks = None
            else:
                logger.debug("proxima fala pronta enquanto esta ainda toca")

            # Uma so escrita, e a thread do locutor e a unica que le: sem isto,
            # duas threads mexeriam na fila e em `_held` ao mesmo tempo, e o
            # resultado dependeria de quem chegasse primeiro.
            with self.state.lock:
                self.pronto = (lote, chunks)

        self.adiantando = threading.Thread(target=trabalhar, name="speaker-adiantar", daemon=True)
        self.adiantando.start()

    def batch(self, first: Utterance, *, esperar: bool = True) -> Utterance:
        """Junta numa unica sintese as frases que ja estao esperando na fila.

        Cortar a resposta em frases serve para comecar a falar antes de o modelo
        terminar de escrever. Mas quando as frases *ja chegaram*, sintetizar uma
        de cada vez so cobra caro: cada frase paga o custo fixo do motor — que
        num motor de rede e uma ida e volta inteira — e esse custo vira silencio
        entre uma e outra. Medindo com a voz online, o buraco passava de um
        segundo.

        Juntar tambem melhora o que se ouve, e nao so o tempo. Um motor de voz
        que recebe as duas frases de uma vez entoa a passagem de uma para a
        outra como quem fala, com a pausa e a respiracao no lugar; recebendo uma
        de cada vez, ele produz duas leituras separadas, e da para ouvir a
        emenda.

        O lote leva so o que ja esta na fila: se o modelo ainda nao escreveu a
        proxima frase, esta sai sozinha e a fala comeca na hora, como antes.
        """
        parts = [first.text]
        length = len(first.text)
        # Só a primeira espera: depois dela, o que já chegou entra sem custo, e
        # o que não chegou fica para o adiantamento, que roda enquanto esta fala
        # já está tocando. `esperar=False` zera até essa primeira espera — é o
        # que o adiantamento usa para não bloquear a thread do áudio.
        espera = ESPERA_LOTE_S if esperar else 0.0

        while length < MAX_BATCH_CHARS:
            try:
                item = self.queue.get(timeout=espera) if espera else self.queue.get_nowait()
            except queue.Empty:
                break
            espera = 0.0

            # Fim de turno, encerramento ou sobra de uma fala ja interrompida:
            # nada disso entra no lote. Guarda para o laco principal tratar.
            if (
                item is None
                or item.endOfTurn
                or item.sinal is not None
                or item.generation != first.generation
            ):
                self.held.appendleft(item)
                break

            parts.append(item.text)
            length += len(item.text) + 1

        if len(parts) == 1:
            return first

        logger.debug("%d frases sintetizadas juntas", len(parts))
        return replace(first, text=" ".join(parts))

    def speak(self, item: Utterance, pronto: list[SpeechChunk] | None = None) -> None:
        with self.anuncio:
            if not self.isCurrent(item.generation):
                return
            logger.info("falando: %s", truncate(item.text))
            self.comecoDoTurno = False
            self.setSpeaking(True)
            self.bus.publish(SpeechStarted(text=item.text))
            if self.envelope is not None:
                self.envelope.begin()

        if pronto is not None:
            self.tocar(item, pronto, medir=False)
            return

        blocos = antecipar(
            synthesizePolished(
                self.engine,
                item.text,
                language=self.language,
                polish=self.polish,
            ),
            pegar=self.esperarBloco,
        )
        try:
            self.tocar(item, blocos, medir=True)
        finally:
            # Fechar e o que avisa a thread de sintese que ninguem mais vai
            # ouvir — numa interrupcao, ela para em vez de sintetizar o resto.
            blocos.close()

    def tocar(self, item: Utterance, stream: Iterable[SpeechChunk], *, medir: bool) -> None:
        """Entrega os blocos de uma fala a placa, ate acabar ou ser interrompida."""
        # Cronometro do TTS: a sintese e preguicosa, o custo real e o tempo ate
        # o primeiro bloco de audio ficar pronto. So vale medir quando a fala foi
        # sintetizada aqui; a adiantada ja veio pronta, com latencia zero.
        inicio = time.monotonic()
        primeiro = True

        for chunk in stream:
            if not self.isCurrent(item.generation):
                logger.debug("fala abortada no meio do audio")
                return

            if primeiro:
                primeiro = False
                self.desistirDaEspera()
                if medir:
                    logger.info(
                        "TTS: primeiro audio em %.0f ms", (time.monotonic() - inicio) * 1000.0
                    )

            self.sink.start(chunk.format)
            # O medidor e alimentado antes da escrita: `write` bloqueia ate o
            # bloco caber no buffer, e medir depois disso jogaria o envelope
            # para tras justamente nos trechos longos.
            if self.envelope is not None:
                self.envelope.feed(chunk.audio, chunk.format)
            for fatia in fatias(chunk):
                if not self.isCurrent(item.generation):
                    logger.debug("fala abortada no meio do audio")
                    return
                # A cada fatia, e nao so no comeco: quando esta fala arranca, o
                # modelo em geral **ainda nao escreveu** a proxima, entao tentar
                # uma vez so nunca encontrava nada na fila. Tentando enquanto o
                # alto-falante trabalha, a sintese seguinte comeca no instante em
                # que a frase fica pronta. As guardas de `adiantar` fazem disto
                # uma comparacao barata nas outras vezes.
                self.adiantar(item.generation)
                self.sink.write(fatia)
                self.tocou()

    # A demora pode ser do modelo, que ainda nao escreveu, ou da voz, que ainda
    # nao sintetizou. As duas esperas acontecem na thread do locutor, entao a
    # frase curta nunca sai por cima da resposta.
    def proximo(self) -> Utterance | None:
        """O proximo item da fila, com a frase de espera se o modelo demorar."""
        if (ate := self.esperaAte) is None:
            return self.queue.get()
        try:
            return self.queue.get(timeout=max(0.0, ate - time.monotonic()))
        except queue.Empty:
            self.dizerEspera()
            # Nada a tocar: volta ao comeco do laco, porque a resposta pode ter
            # chegado durante a frase, e ja estar preparada.
            return Utterance("", self.state.generation, sinal=())

    def esperarBloco(self, fila: queue.Queue) -> Any:
        """O proximo bloco de audio, com a frase de espera se a voz demorar."""
        while (ate := self.esperaAte) is not None:
            try:
                return fila.get(timeout=max(0.0, ate - time.monotonic()))
            except queue.Empty:
                self.dizerEspera()
        return fila.get()

    def dizerEspera(self) -> None:
        """Toca a frase de espera, uma vez por resposta.

        Como o sinal, nao publica `SpeechStarted`: a face continua pensando, e o
        microfone ja esta fechado desde que ela comecou a pensar.
        """
        with self.anuncio:
            if self.esperaAte is None:
                return
            self.esperaAte = None
            # Ha som saindo: quem quer reabrir o microfone precisa saber.
            with self.state.lock:
                self.idle.clear()
                self.soSinal = False
                geracao = self.state.generation
        try:
            for chunk in self.espera.escolher():
                self.sink.start(chunk.format)
                for fatia in fatias(chunk):
                    if not self.isCurrent(geracao):
                        return
                    # A resposta que chegar agora e sintetizada enquanto isto toca.
                    self.adiantar(geracao)
                    self.sink.write(fatia)
                    self.tocou()
        except SpeechError as exc:
            self.falhou(exc, geracao)
        except Exception:
            logger.exception("a frase de espera falhou")

    def tocarSinal(self, chunks: tuple[SpeechChunk, ...]) -> None:
        """Toca um som pronto, sem anunciar fala.

        De proposito, nao publica `SpeechStarted`/`SpeechFinished` e nao mexe no
        envelope: um sinal nao e uma frase. A face nao deve mudar de expressao
        por causa dele, e — mais importante — quem escuta `SpeechStarted` pausa
        o microfone. Um bipe que pausasse a escuta faria o robo ficar surdo no
        exato instante em que anuncia que esta ouvindo.
        """
        for chunk in chunks:
            self.sink.start(chunk.format)
            self.sink.write(chunk.audio)
            self.tocou()

    def isCurrent(self, generation: int) -> bool:
        with self.state.lock:
            return generation == self.state.generation

    def setSpeaking(self, value: bool) -> None:
        with self.state.lock:
            self.state.speaking = value
