"""Orquestrador: liga mensagem do usuario, LLM e voz.

Roda numa thread propria para que a interface (face ou terminal) nunca bloqueie
esperando o modelo. Cada mensagem recebida vira um "turno":

    usuario -> ThinkingStarted -> LLM (streaming) -> frases -> voz -> SpeechFinished

Como o texto e cortado em frases assim que elas fecham, a primeira frase ja esta
sendo falada enquanto o modelo ainda escreve o resto.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Iterator

from roboteye.core.braveza import Braveza
from roboteye.core.contas import responder as responderConta
from roboteye.core.cumprimentos import responder as responderCumprimento
from roboteye.core.events import (
    AssistantReply,
    ErrorOccurred,
    EventBus,
    ThinkingStarted,
    UserMessage,
)
from roboteye.core.humor import simplificar
from roboteye.core.neutroPt import neutralize
from roboteye.core.palavrasProibidas import TROCA_GENTIL, temPalavraProibida
from roboteye.core.piadas import Piadas
from roboteye.core.quantidades import responder as responderQuantidade
from roboteye.core.relogio import responder as responderHora
from roboteye.core.text import cortarLaco, pararNoLaco, streamSentences, truncate
from roboteye.llm.base import LLMClient, LLMError
from roboteye.llm.fallback import FallbackLLMClient
from roboteye.llm.memory import ConversationMemory
from roboteye.llm.persona import PersonaStore
from roboteye.loggingSetup import getLogger
from roboteye.speech.speaker import Speaker

logger = getLogger(__name__)

#: Depois de tanto tempo sem pergunta, a conversa recomeça do zero. Num robô de
#: corredor, quem pergunta agora quase nunca é quem perguntou antes; e uma
#: resposta ruim no histórico vira molde para as seguintes num modelo de 1B.
ESQUECER_APOS_S = 120.0


#: Dita quando o modelo falha antes da primeira frase.
FALHOU = "Não consegui responder agora. Pode repetir?"
FALHOU_EN = "I couldn't answer that. Could you say it again?"


class Assistant:
    """Consome mensagens do usuario e produz resposta falada."""

    def __init__(
        self,
        *,
        llm: LLMClient,
        memory: ConversationMemory,
        speaker: Speaker,
        bus: EventBus,
        persona: PersonaStore | None = None,
        language: str = "en",
        linguagemNeutra: bool = False,
        esquecerAposS: float = ESQUECER_APOS_S,
    ) -> None:
        self.llm = llm
        self.memoryStore = memory
        self.speaker = speaker
        self.bus = bus
        self.persona = persona
        self.language = language
        #: Reescreve o que o robo diz de si sem marcar genero (`core/neutroPt.py`).
        #: So existe a versao em portugues: e a lingua em que quase todo
        #: adjetivo flexiona, e a unica em que o robo fala hoje.
        self.linguagemNeutra = linguagemNeutra and language.lower().startswith("pt")

        self.esquecerAposS = esquecerAposS
        self.ultimoTurno: float | None = None
        #: Piadas respondidas sem o modelo, que nao entende graca (`core/piadas.py`).
        #: So em portugues: as formas que ela reconhece sao as daqui.
        self.piadas = Piadas() if language.lower().startswith("pt") else None
        #: Xingamento respondido bravo, sem o modelo (`core/braveza.py`).
        self.braveza = Braveza()

        #: Cada item leva o turno em que foi pedido; ver `cancelado`.
        self.inbox: queue.Queue[tuple[str, int] | None] = queue.Queue()
        #: Sobe a cada pergunta nova e a cada interrupcao. Calar o locutor nao
        #: basta: o modelo segue escrevendo, e as frases que ele fecha depois
        #: entrariam na fila ja limpa, por cima da resposta nova.
        self.turno = 0
        self.turnoLock = threading.RLock()
        #: O que ja foi dito no turno em curso; sobrevive a um erro no meio dele.
        self.spoken: list[str] = []
        self.thread: threading.Thread | None = None
        self.busy = threading.Event()
        self.closing = threading.Event()

    # -- ciclo de vida -----------------------------------------------------
    def start(self) -> None:
        """Inicia a thread do assistente. Idempotente."""
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self.run, name="assistant", daemon=True)
        self.thread.start()

    def close(self, *, timeout: float = 5.0) -> None:
        if self.thread is None:
            return

        # Sinaliza antes do join: se o modelo ainda estiver respondendo, fechar o
        # cliente HTTP aborta o stream de proposito, e o erro daí decorrente nao
        # deve virar uma mensagem de falha na tela do usuario.
        self.closing.set()
        self.inbox.put(None)
        self.thread.join(timeout=timeout)
        self.thread = None
        self.llm.close()

    def __enter__(self) -> Assistant:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # -- entrada -----------------------------------------------------------
    def submit(self, text: str) -> None:
        """Envia uma mensagem do usuario. Interrompe a fala em andamento."""
        message = text.strip()
        if not message:
            return

        # Barge-in: quem fala por ultimo e o usuario.
        turno = self.cancelarTurno()
        self.bus.publish(UserMessage(text=message))
        self.inbox.put((message, turno))

    def sayDirectly(self, text: str) -> None:
        """Faz o robo falar um texto fixo, sem passar pelo modelo.

        Usado para saudacoes e falas ociosas.
        """
        # A saudacao vem do `.env`, escrita a mao, e escapa da persona.
        if self.linguagemNeutra:
            text = neutralize(text)
        self.bus.publish(AssistantReply(text=text))
        self.speaker.say(text)
        self.speaker.endTurn()

    def interrupt(self) -> None:
        """Cala a fala em andamento sem descartar o historico."""
        self.cancelarTurno()

    def cancelarTurno(self) -> int:
        """Cala a voz e invalida a resposta em curso. Devolve o turno novo."""
        with self.turnoLock:
            self.turno += 1
            self.speaker.interrupt()
            return self.turno

    def cancelado(self, turno: int) -> bool:
        return turno != self.turno

    def dizer(self, sentence: str, turno: int) -> bool:
        """Manda a frase para a voz, se o turno ainda vale.

        Sob o cadeado de `cancelarTurno`: uma pergunta que chegasse entre
        conferir e falar deixaria passar uma frase da resposta velha.
        """
        with self.turnoLock:
            if self.cancelado(turno):
                return False
            self.speaker.say(sentence)
            return True

    def enquantoVale(self, tokens: Iterator[str], turno: int) -> Iterator[str]:
        """O fluxo do modelo, ate o turno ser cancelado."""
        for token in tokens:
            if self.cancelado(turno):
                logger.info("resposta interrompida: a pessoa ja seguiu adiante")
                return
            yield token

    @property
    def memory(self) -> ConversationMemory:
        """Historico da conversa (usado pelo comando `/limpar`)."""
        return self.memoryStore

    # -- ensinar -----------------------------------------------------------
    def teach(self, fact: str) -> bool:
        """Ensina um fato, que passa a valer da proxima resposta em diante."""
        if self.persona is None:
            return False
        if not self.persona.remember(fact):
            return False
        self.reloadPersona()
        return True

    def forget(self, needle: str) -> int:
        """Esquece os fatos que contenham `needle`. Devolve quantos sairam."""
        if self.persona is None:
            return 0
        removidos = self.persona.forget(needle)
        if removidos:
            self.reloadPersona()
        return removidos

    def facts(self) -> tuple[str, ...]:
        """Tudo que ela aprendeu ate agora."""
        return self.persona.loadFacts() if self.persona else ()

    def reloadPersona(self) -> None:
        """Rele a persona do disco e troca o prompt de sistema em uso.

        Permite editar o arquivo com o robo rodando e ver o efeito na proxima
        resposta, sem reiniciar nada.
        """
        if self.persona is None:
            return
        persona = self.persona.load(self.language)
        self.memoryStore.replaceSystemPrompt(persona.systemPrompt())
        logger.info("persona recarregada (%d fatos)", len(persona.facts))

    @property
    def isBusy(self) -> bool:
        return self.busy.is_set()

    # -- troca de IA -------------------------------------------------------
    def definirModoIa(self, modo: str) -> None:
        """Aplica o switch de IA do app: "local" (Pi) ou "nuvem" (rede).

        So o cliente com reserva (`FallbackLLMClient`) sabe trocar. Sem reserva
        configurada — um `.env` que so tem a IA de rede, ou so a local — nao ha
        o que alternar, e o pedido apenas vira uma linha de log.
        """
        if isinstance(self.llm, FallbackLLMClient):
            self.llm.definirModo(modo)
        else:
            logger.info("switch de IA ignorado: sem reserva local configurada (modo=%s)", modo)

    # -- thread ------------------------------------------------------------
    def run(self) -> None:
        logger.debug("assistente iniciado (llm=%s)", self.llm.name)
        while True:
            item = self.inbox.get()
            if item is None:
                break

            # Se o usuario mandou varias mensagens de uma vez, responde so a ultima.
            message, turno = self.latest(item)

            self.busy.set()
            respondeu = False
            try:
                self.handleTurn(message, turno)
                respondeu = True
            except LLMError as exc:
                self.report(exc, source="llm")
                self.fecharTurnoQueFalhou(turno)
            except Exception as exc:
                self.report(exc, source="assistant")
                self.fecharTurnoQueFalhou(turno)
            finally:
                self.busy.clear()

            # O Gemma 3 no Ollama só reaproveita o cache até o último checkpoint,
            # e a resposta guardada (neutralizada, em frases) não é o texto que o
            # modelo gerou: sem isto, cada pergunta relia o histórico inteiro
            # (medido no Pi: de 4 a 8 s, crescendo a cada turno). Aquecido aqui,
            # com a Atlas ainda falando, a próxima paga só a pergunta nova. Fora
            # do `busy`, para não calar o "Oi?" de quem chama nesse meio-tempo;
            # e só se ninguém já perguntou de novo, que aí é ela que aquece.
            if respondeu and self.inbox.empty():
                try:
                    self.llm.warmConversation(self.memoryStore.buildNextPrefix())
                except Exception as exc:
                    # So um adiantamento: sem ele a proxima resposta demora mais.
                    # Solto, o erro matava esta thread e ela nao respondia mais.
                    logger.warning("nao consegui aquecer a conversa: %s", exc)

        logger.debug("assistente encerrado")

    def fecharTurnoQueFalhou(self, turno: int) -> None:
        """Fecha a resposta interrompida por erro, na voz e no historico.

        A pergunta sem resposta ficava no historico, e a seguinte ia ao modelo
        com duas perguntas coladas. Depois de `report`, que reabre o microfone:
        a fala daqui o pausa de novo.
        """
        if self.closing.is_set():
            return
        if self.spoken:
            self.memoryStore.addAssistant(" ".join(self.spoken))
        else:
            fala = FALHOU if self.piadas else FALHOU_EN
            self.memoryStore.addAssistant(fala)
            self.dizer(fala, turno)
        self.speaker.endTurn()

    def report(self, exc: Exception, *, source: str) -> None:
        """Registra uma falha do turno, exceto quando ela vem do encerramento."""
        if self.closing.is_set():
            # Fechar o cliente HTTP durante um stream levanta erro de socket:
            # e o mecanismo de cancelamento, nao um problema a relatar.
            logger.debug("falha durante o encerramento, ignorada: %s", exc)
            return

        logger.error("falha em %s: %s", source, exc)
        self.bus.publish(ErrorOccurred(message=str(exc), source=source))

    def latest(self, item: tuple[str, int]) -> tuple[str, int]:
        """Descarta mensagens enfileiradas mais antigas, mantendo a ultima."""
        while True:
            try:
                queued = self.inbox.get_nowait()
            except queue.Empty:
                return item
            if queued is None:
                self.inbox.put(None)
                return item
            item = queued

    def handleTurn(self, message: str, turno: int | None = None) -> None:
        if turno is None:
            turno = self.turno
        self.spoken = []
        logger.info("usuario: %s", truncate(message))
        agora = time.monotonic()
        if self.ultimoTurno is not None and agora - self.ultimoTurno >= self.esquecerAposS:
            if len(self.memoryStore):
                logger.info(
                    "conversa parada ha %.0f s; comecando do zero", agora - self.ultimoTurno
                )
            self.memoryStore.clear()
            self.braveza.seguidos = 0  # quem chega agora nao xingou ninguem
        self.ultimoTurno = agora
        self.memoryStore.addUser(message)

        pronta = None
        if self.piadas:  # so em portugues; conta antes de piada (`core/contas.py`)
            pronta = (
                self.braveza.responder(message)
                or responderConta(message)
                or responderQuantidade(message)
                or responderHora(message)
                or responderCumprimento(message)
                or self.piadas.responder(message, agora)
            )
        if pronta is not None:
            # Sem `ThinkingStarted`: nao ha o que pensar, e a cara de pensativa
            # antes de rir de uma piada desmancharia a graca. O microfone pausa
            # do mesmo jeito, no `SpeechStarted` da fala.
            if not self.dizer(pronta, turno):
                self.memoryStore.esquecerPergunta()
                return
            self.memoryStore.addAssistant(pronta)
            self.bus.publish(AssistantReply(text=pronta))
            self.speaker.endTurn()
            logger.info("assistente: %s [pronta]", truncate(pronta))
            return

        # Sob o cadeado de `cancelarTurno`: a frase de espera, armada aqui, nao
        # pode sair depois de um `/parar`. O fim do turno devolve o microfone.
        with self.turnoLock:
            if self.cancelado(turno):
                self.memoryStore.esquecerPergunta()
                self.speaker.endTurn()
                return
            self.bus.publish(ThinkingStarted())

        spoken = self.spoken
        ditas: set[str] = set()
        tokens = pararNoLaco(
            self.enquantoVale(self.llm.streamReply(self.memoryStore.buildPrompt()), turno)
        )
        for sentence in streamSentences(tokens):
            sentence = cortarLaco(sentence)
            # O modelo pequeno as vezes entra em laco e repete a mesma frase:
            # dita uma vez, a repeticao so atrasa e soa quebrada.
            chave = simplificar(sentence)
            if chave in ditas:
                logger.info("frase repetida pelo modelo, pulada: %s", truncate(sentence))
                continue
            ditas.add(chave)
            # Antes da voz e da legenda, e tambem do historico: guardar a versao
            # com genero ensinaria o modelo a repeti-la na resposta seguinte.
            if self.linguagemNeutra:
                sentence = neutralize(sentence)
            if temPalavraProibida(sentence):
                # O modelo escorregou (ou alguem pediu um palavrao): a frase
                # nao chega nem a voz, nem a legenda, nem ao historico.
                logger.warning("frase com palavra proibida trocada: %s", truncate(sentence))
                if TROCA_GENTIL in spoken:
                    continue
                sentence = TROCA_GENTIL
            if not self.dizer(sentence, turno):
                break
            spoken.append(sentence)

        reply = " ".join(spoken).strip()
        if reply.endswith((",", ";", ":")):  # o resto da frase nao foi dito
            reply = reply[:-1] + "."
        if not reply:
            self.memoryStore.esquecerPergunta()
        if self.cancelado(turno):
            # O que ela chegou a dizer fica no historico; nao vira resposta na
            # tela, que ja espera a da pergunta nova.
            self.memoryStore.addAssistant(reply)
            self.speaker.endTurn()
            return
        if not reply:
            logger.warning("o modelo devolveu uma resposta vazia")
            self.speaker.endTurn()
            return

        self.memoryStore.addAssistant(reply)
        self.bus.publish(AssistantReply(text=reply))
        self.speaker.endTurn()
        logger.info("assistente: %s", truncate(reply))
