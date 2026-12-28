"""Raiz de composicao.

Este e o unico lugar que sabe como as pecas se encaixam. Os subsistemas recebem
suas dependencias prontas e nunca constroem umas as outras, o que mantem cada um
substituivel e testavel isoladamente.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from types import TracebackType

from roboteye.config import LLMSettings, Settings, isArm
from roboteye.core.assistant import Assistant
from roboteye.core.controle import ControleRemoto
from roboteye.core.events import (
    ConexaoMudou,
    ErrorOccurred,
    Event,
    EventBus,
    ListeningChanged,
    Notice,
    Shutdown,
    SpeechFinished,
    SpeechHeard,
    SpeechStarted,
    ThinkingStarted,
)
from roboteye.core.frases import MICROFONE
from roboteye.core.telemetriaConversa import PublicadorMqtt, TelemetriaConversa
from roboteye.face.app import FaceApp
from roboteye.hearing import (
    AvisaAoFecharFrase,
    AvisaDoMicrofone,
    AvisaDoNome,
    HearingError,
    Ouvido,
    createEars,
    dirigidoAoRobo,
)
from roboteye.hearing.gatilho import Conversa, pareceRuido
from roboteye.llm.base import LLMClient
from roboteye.llm.factory import createLlmClient
from roboteye.llm.memory import ConversationMemory
from roboteye.llm.persona import PersonaStore
from roboteye.loggingSetup import getLogger
from roboteye.speech import sinal
from roboteye.speech.base import SpeechError
from roboteye.speech.envelope import SpeechEnvelope
from roboteye.speech.factory import createTtsEngine
from roboteye.speech.placas import placas
from roboteye.speech.player import createAudioSink
from roboteye.speech.polish import AudioPolish
from roboteye.speech.speaker import Speaker
from roboteye.ui.console import ConsoleChat

logger = getLogger(__name__)


@dataclass(slots=True)
class Application:
    """Aplicacao montada e pronta para rodar."""

    settings: Settings
    bus: EventBus
    llm: LLMClient
    memory: ConversationMemory
    speaker: Speaker
    assistant: Assistant
    #: Ponte entre o audio que toca e a face que o anima. O locutor escreve,
    #: a face le; e por isso que ele nasce aqui, e nao dentro de um dos dois.
    envelope: SpeechEnvelope
    #: None quando a escuta esta desligada, que e o padrao.
    ears: Ouvido | None = None
    ouvindo: threading.Thread | None = None
    #: Relogio do "Oi?" — armado ao ser chamada, cancelado quando a pergunta vem.
    chamado: threading.Timer | None = None
    #: A janela de "fui chamada ha pouco". Nasce em `_escutar`; o sinal de fim
    #: de captura a consulta para nao apitar quando e a sala que esta falando.
    conversa: Conversa | None = None
    #: Se o sinal de "peguei sua pergunta" ja saiu neste turno. Ver
    #: `_avisar_que_peguei_a_pergunta`.
    aviseiDoFim: bool = False
    #: O nome ja apareceu na frase que ainda esta sendo dita. Ver `aoOuvirONome`.
    nomeNoMeio: bool = False
    #: Rede de seguranca da pausa da escuta. Um microfone que fica pausado e um
    #: robo surdo — pior que um lento —, entao a pausa tem prazo de validade.
    destravarEscuta: threading.Timer | None = None
    #: Ouve o barramento MQTT pelo switch de IA do app (local/nuvem). None
    #: enquanto a face nao subiu; nasce em `start`.
    controle: ControleRemoto | None = None
    #: Publica `escuta` e `ia` em robo/telemetria/. Nasce em `start`.
    telemetria: PublicadorMqtt | None = None

    # -- construcao --------------------------------------------------------
    @classmethod
    def build(cls, settings: Settings) -> Application:
        """Instancia todos os subsistemas sem ainda carregar modelos."""
        bus = EventBus()

        personaStore = PersonaStore(
            settings.llm.personaDir, settings.llm.persona, curto=settings.llm.promptCurto
        )
        persona = personaStore.load(settings.llm.replyLanguage)
        logger.info("persona %r carregada (%d fatos aprendidos)", persona.name, len(persona.facts))
        conferirOTamanhoDaPersona(persona.systemPrompt(), settings.llm)

        memory = ConversationMemory(
            persona.systemPrompt(),
            maxMessages=settings.llm.historyMessages,
        )

        llm = createLlmClient(settings.llm)
        envelope = SpeechEnvelope()

        def announceVoiceSwitch(message: str) -> None:
            # Aviso, nao erro: a fala continua, entao a face nao deve ficar brava
            # nem interromper o que esta dizendo. Mas precisa aparecer — trocar
            # de voz em silencio faz quem ouve procurar o problema na
            # configuracao, que e o unico lugar onde ele nao esta.
            logger.warning("%s", message)
            bus.publish(Notice(message=message, source="speech"))

        speaker = Speaker(
            engine=createTtsEngine(settings.voice, onVoiceSwitch=announceVoiceSwitch),
            sink=createAudioSink(settings.voice),
            bus=bus,
            envelope=envelope,
            language=settings.voice.language,
            polish=AudioPolish(gain=settings.voice.gain, trebleHz=settings.voice.trebleHz),
        )
        placas.aoMudar = speaker.conferirSaida
        assistant = Assistant(
            llm=llm,
            memory=memory,
            speaker=speaker,
            bus=bus,
            persona=personaStore,
            language=settings.llm.replyLanguage,
            linguagemNeutra=settings.llm.linguagemNeutra,
        )

        return cls(
            settings=settings,
            bus=bus,
            llm=llm,
            memory=memory,
            speaker=speaker,
            assistant=assistant,
            envelope=envelope,
            ears=createEars(settings.hearing),
        )

    # -- ciclo de vida -----------------------------------------------------
    def start(self, *, warmUp: bool = True) -> None:
        """Sobe as threads de trabalho e, opcionalmente, pre-carrega a voz."""
        self.speaker.start()
        self.assistant.start()

        if warmUp:
            try:
                self.speaker.warmUp()
            except SpeechError as exc:
                logger.warning("voz indisponivel: %s", exc)
                self.bus.publish(ErrorOccurred(message=str(exc), source="speech"))

            # O LLM aquece em segundo plano: nao ha razao para segurar a face
            # esperando o modelo subir na GPU. Vai junto a persona, que e o que
            # a conversa vai usar de verdade — ver `OllamaClient.warm_up`.
            threading.Thread(
                target=self.llm.warmUp,
                args=(self.assistant.memory.buildPrompt(),),
                name="llm-warmup",
                daemon=True,
            ).start()

        self.abrirOuvidos()
        self.ouvirControle()
        self.contarConversa()
        self.darBomDia()

    def contarConversa(self) -> None:
        """Publica como a escuta e a IA se sairam em cada turno (sem o texto)."""
        if self.telemetria is not None:
            return
        web, ouvir, llm = self.settings.web, self.settings.hearing, self.llm
        self.telemetria = PublicadorMqtt(host=web.mqttHost, port=web.mqttPort)

        def origem() -> str | None:
            usandoRede = getattr(llm, "usingPrimary", None)
            return None if usandoRede is None else ("pc" if usandoRede else "pi")

        def modelo() -> str:
            configurado = self.settings.llm
            naReserva = not getattr(llm, "usingPrimary", True)
            return (configurado.fallbackModel if naReserva else "") or configurado.model

        TelemetriaConversa(
            self.telemetria,
            modeloIa=modelo,
            modeloEscuta=ouvir.voskModel if ouvir.backend == "vosk" else ouvir.backend,
            origemIa=origem,
        ).ligar(self.bus)

    def ouvirControle(self) -> None:
        """Passa a ouvir o switch de IA do app pelo barramento MQTT.

        O comando entra pela ponte Bluetooth (outro processo) e sai no broker
        local; e por ele que os dois processos se falam. Sem broker, o switch
        fica sem efeito e a face segue no modo em que estava — por isso o
        receptor nunca levanta.
        """
        if self.controle is not None:
            return
        self.controle = ControleRemoto(self.assistant.definirModoIa)
        self.controle.escutar(host=self.settings.web.mqttHost, port=self.settings.web.mqttPort)

    def darBomDia(self) -> None:
        """Fala a primeira frase, se houver uma configurada.

        Numa thread porque a sintese da primeira frase carrega o motor de voz, e
        segurar o arranque nela deixaria a tela preta por segundos.
        """
        frase = self.settings.llm.saudacao.strip()
        if not frase:
            return

        def falar() -> None:
            try:
                self.assistant.sayDirectly(frase)
            except Exception as exc:
                # Sem passar pelo LLM: e uma frase fixa, e ela precisa sair
                # mesmo com a IA fora do ar. Falhando, o robo sobe calado — o
                # que ja e a informacao que a saudacao existe para dar.
                logger.warning("nao consegui dar bom dia: %s", exc)

        threading.Thread(target=falar, name="saudacao", daemon=True).start()

    def abrirOuvidos(self) -> None:
        """Poe o robo para escutar, se houver microfone configurado."""
        if self.ears is None or self.ouvindo is not None:
            return

        # A Atlas nao pode se ouvir: o microfone esta a centimetros da caixinha,
        # e sem isto ela transcreve a propria voz e responde a si mesma, em laco.
        # Os eventos de fala ja existem — so faltava alguem escutar por eles.
        ouvido = self.ears
        self.bus.subscribe(lambda e: ouvido.pausar(), eventType=SpeechStarted)
        self.bus.subscribe(self.aoTerminarDeFalar, eventType=SpeechFinished)

        # **Pensar e transcrever nao cabem juntos em quatro nucleos.**
        #
        # O Ollama usa todos os nucleos que encontra e o reconhecimento pede
        # tres; somando a face, sao oito threads disputando quatro. Medido neste
        # Pi, a mesma pergunta ao mesmo modelo:
        #
        #     sozinho              primeiro token   200 ms   resposta   1,4 s
        #     disputando           primeiro token  3300 ms   resposta  24,6 s
        #
        # Dez vezes mais lento — e foi assim que uma resposta estourou o teto de
        # 60 s e o robo nao respondeu nada. A escuta para enquanto ela pensa: o
        # robo ja esta comprometido com a pergunta que recebeu, e transcrever a
        # sala nesse meio-tempo custa justamente a resposta.
        self.bus.subscribe(self.pararDeEscutarParaPensar, eventType=ThinkingStarted)
        # Um turno que falha nao passa por `SpeechFinished`: a escuta voltaria
        # so no proximo, e ate la o robo estaria surdo.
        self.bus.subscribe(self.aoFalhar, eventType=ErrorOccurred)

        # Chamar o nome e ficar no silencio e a pior parte de conversar com este
        # robo: quem falou nao sabe se foi ouvido, entao repete o nome — e a
        # repeticao chega justo enquanto a primeira ainda esta sendo tratada. Um
        # som curto fecha esse buraco na hora, sem esperar sintese nenhuma.
        self.bus.subscribe(self.avisarQueEstouOuvindo, eventType=ListeningChanged)

        # E o outro lado do par: um som ao fechar a captura da frase seguinte,
        # para quem perguntou saber que pode parar de falar. Vem do microfone e
        # nao do reconhecimento de proposito — esperar a transcricao custaria
        # quase dois segundos, e o aviso chegaria depois de a pessoa ja ter
        # desistido de esperar.
        if isinstance(ouvido, AvisaAoFecharFrase):
            ouvido.aoFecharFrase(self.avisarQueTermineiDeOuvir)
        if isinstance(ouvido, AvisaDoNome):
            ouvido.aoOuvirONome(self.aoOuvirONome)
            ouvido.aoSumirONome(self.aoSumirONome)
        if isinstance(ouvido, AvisaDoMicrofone):
            ouvido.aoMudarMicrofone(lambda ok: self.bus.publish(ConexaoMudou(MICROFONE, ok=ok)))
            ouvido.aoOuvirZumbido(
                lambda: self.bus.publish(Notice(message="microfone com zumbido", source="hearing"))
            )

        self.ouvindo = threading.Thread(target=self.escutar, name="ouvidos", daemon=True)
        self.ouvindo.start()

    def escutar(self) -> None:
        """Roda a escuta e entrega ao assistente o que foi dirigido ao robo."""
        assert self.ears is not None
        # Chamar o nome abre uma janela em que a frase seguinte e aceita sem
        # ele — que e como as pessoas falam: "Atlas!" ... "quanto e dois mais dois?"
        conversa = Conversa(self.settings.hearing.janelaS)
        # Guardada tambem no objeto: quem avisa o fim da captura roda a partir
        # do microfone e precisa saber se a janela esta aberta.
        self.conversa = conversa
        try:
            for transcricao in self.ears.escutar():
                jaReagi, self.nomeNoMeio = self.nomeNoMeio, False
                pergunta = dirigidoAoRobo(
                    transcricao.texto, self.settings.hearing.wakeWord, conversa=conversa
                )
                # Publicado para toda transcricao, dirigida ou nao: a tela de
                # debug mostra ate o que o robo ouviu e ignorou, que e metade do
                # trabalho de descobrir por que ele nao respondeu.
                self.bus.publish(
                    SpeechHeard(
                        raw=transcricao.texto,
                        accepted=pergunta,
                        ms=transcricao.ms,
                        confidence=transcricao.confianca,
                        noSpeech=transcricao.semFala,
                    )
                )
                if pergunta is None:
                    # INFO, e nao debug: "o robo nao me escuta" e a queixa mais
                    # comum, e sem esta linha nao ha como saber se ele nao
                    # ouviu, ouviu errado, ou ouviu e achou que nao era com ele
                    # — tres problemas diferentes, com tres consertos
                    # diferentes. So aparece quando houve transcricao de
                    # verdade, entao uma sala quieta nao enche o log.
                    logger.info("ouvi %r, mas nao era comigo", transcricao.texto)
                    # Chamada sem pergunta ("Atlas!") abre a janela: a face
                    # mostra que esta esperando, que e o unico jeito de quem
                    # falou saber que foi ouvido antes de fazer a pergunta.
                    if conversa.aberta():
                        if not jaReagi:
                            self.bus.publish(ListeningChanged(active=True))
                        self.perguntarSeFicouNoAr()
                    elif jaReagi:
                        # Parecia o nome, e a frase inteira mostrou que nao era.
                        self.desfazerONome()
                    continue
                if pareceRuido(pergunta):
                    # Pede de novo sem passar pelo modelo nem pelo histórico, e
                    # deixa a janela aberta para a pergunta vir sem o nome.
                    logger.info(
                        "ouvi %r, solto demais para ser pergunta; pedindo de novo", pergunta
                    )
                    conversa.abrir()
                    # O "Oi?" ja estava armado desde o nome, e sairia em seguida.
                    self.cancelarPergunta()
                    self.assistant.sayDirectly("Não entendi. Pode repetir?")
                    continue
                logger.info("ouvi: %s", pergunta)
                self.cancelarPergunta()
                self.bus.publish(ListeningChanged(active=False))
                self.avisarQuePegueiAPergunta()
                self.assistant.submit(pergunta)
        except HearingError as exc:
            logger.warning("escuta indisponivel: %s", exc)
            self.bus.publish(ErrorOccurred(message=str(exc), source="hearing"))
        except Exception:
            logger.exception("a escuta parou")

    def aoOuvirONome(self) -> None:
        """Reage ao nome com a frase ainda no meio: a face vira e o sinal toca.

        So mostra que ouviu. A pergunta continua sendo captada, e quem responde e
        a frase inteira, uma vez so. Pensando ou falando ela nao se interrompe: o
        microfone esta pausado, e o nome que chegasse aqui poderia ser o que ela
        mesma acabou de dizer.
        """
        if self.assistant.isBusy or not self.speaker.waitUntilIdle(0):
            return
        if not self.nomeNoMeio:
            logger.info("ouvi meu nome")
            self.nomeNoMeio = True
            self.bus.publish(ListeningChanged(active=True))
        # So o som ouviu: pode ser engano, e "Oi?" sairia para ninguem. Se o Vosk
        # escrever o nome nesta frase, o aviso chega de novo.
        if not getattr(self.ears, "soPeloSom", False):
            self.perguntarSeFicouNoAr()

    def aoSumirONome(self) -> None:
        """A frase do nome acabou em nada: ninguem esta esperando resposta."""
        reagi, self.nomeNoMeio = self.nomeNoMeio, False
        # Com a janela aberta houve um chamado de verdade antes, e ele continua.
        if reagi and not (self.conversa is not None and self.conversa.aberta()):
            self.desfazerONome()

    def desfazerONome(self) -> None:
        self.cancelarPergunta()
        self.bus.publish(ListeningChanged(active=False))

    def nivelDoOuvido(self) -> float | None:
        """RMS atual do microfone, para a face; None se a escuta nao mede nivel.

        So o Vosk mede hoje. O Whisper captura por outro caminho, e sem nivel a
        face continua mostrando que ouve — so nao pulsa com a voz.
        """
        nivel = getattr(self.ears, "nivel", None)
        return nivel if isinstance(nivel, float) else None

    def avisarQueEstouOuvindo(self, evento: Event) -> None:
        """Toca o sinal quando a janela de escuta abre. So na abertura.

        Fechar a janela nao merece som: ou veio a pergunta — e a resposta e o
        aviso —, ou o tempo passou, e um som para "desisti de esperar" so
        atrapalha quem ja voltou a fazer outra coisa.
        """
        if not isinstance(evento, ListeningChanged) or not evento.active:
            return
        try:
            self.speaker.sinalizar(sinal.escutando())
            logger.info("sinal: estou ouvindo, pode perguntar")
        except Exception as exc:
            # O sinal e conforto, nao funcao: falhar aqui nao pode impedir o
            # robo de ouvir a pergunta que vem em seguida.
            logger.debug("nao consegui tocar o sinal de escuta: %s", exc)

    def pararDeEscutarParaPensar(self, evento: Event) -> None:
        """Cala o microfone enquanto ela pensa, com prazo de validade.

        A pausa em si e o que devolve os nucleos ao modelo. O prazo e a rede de

        seguranca: os eventos cobrem os caminhos conhecidos, mas um microfone
        que fica pausado e um robo surdo — e um robo surdo e pior que um lento.
        O relogio garante que a escuta volta mesmo que um caminho novo esqueca
        de avisar. O prazo e o do proprio modelo, com folga: se ele estourou, ja
        nao ha resposta a proteger.
        """
        if self.ears is not None:
            self.ears.pausar()
        # So depois da pausa: a frase de espera nao pode entrar no microfone.
        self.speaker.esperarResposta()
        self.cancelarDestravamento()
        timer = threading.Timer(self.settings.llm.timeout + 15.0, self.voltarAEscutar)
        timer.daemon = True
        self.destravarEscuta = timer
        timer.start()

    def cancelarDestravamento(self) -> None:
        if self.destravarEscuta is not None:
            self.destravarEscuta.cancel()
            self.destravarEscuta = None

    def aoTerminarDeFalar(self, evento: Event) -> None:
        if isinstance(evento, SpeechFinished) and evento.pensando:
            return  # acabou a resposta velha; quem reabre e o fim da nova
        self.voltarAEscutar()

    def voltarAEscutar(self) -> None:
        """Fim do turno: a escuta volta e o proximo sinal fica liberado."""
        self.cancelarDestravamento()
        self.speaker.desistirDaEspera()
        self.aviseiDoFim = False
        if self.ears is not None:
            self.ears.retomar()

    def aoFalhar(self, evento: Event) -> None:
        """Devolve a escuta depois de um erro, sem se ouvir nem ficar surda.

        O modelo pode cair com frases ja na fila da voz. Abrir o microfone ali
        fazia ela se ouvir, e a frase seguinte o fechava de novo sem ninguem
        para reabrir: o fim do turno nunca era anunciado. Entao, com fala
        pendente, o erro so marca o fim do turno, e quem abre e o
        `SpeechFinished` de sempre.
        """
        if getattr(evento, "source", "") != "speech":
            self.speaker.desistirDaEspera()  # antes de olhar se ha som saindo
        if self.speaker.waitUntilIdle(0):
            self.voltarAEscutar()
        elif isinstance(evento, ErrorOccurred) and evento.source != "speech":
            # Erro da voz nao encerra o turno: o assistente ainda vai marca-lo.
            self.speaker.endTurn()

    def avisarQuePegueiAPergunta(self) -> None:
        """O sinal de "peguei, estou pensando", quando ele ainda nao saiu.

        No caminho de duas etapas ("Atlas" ... pergunta) ele ja saiu la atras,
        no fim da captura — 1,9 s antes, porque nao esperou a transcricao. Mas
        quem pergunta tudo de uma vez ("Atlas, qual seu nome?") nao abre janela
        nenhuma, e nao ouvia sinal algum: a primeira coisa que chegava era a
        resposta, e ate ela o robo parecia nao ter escutado.
        """
        if self.aviseiDoFim:
            return
        try:
            self.speaker.sinalizar(sinal.ouvi())
            logger.info("sinal: peguei sua pergunta")
        except Exception as exc:
            logger.debug("nao consegui tocar o sinal de pergunta recebida: %s", exc)

    def avisarQueTermineiDeOuvir(self) -> None:
        """Toca o sinal de fecho quando a captura de uma frase termina.

        **So com a janela aberta.** Um microfone aberto numa sala fecha uma
        captura a cada frase que alguem diz por perto, e sem esta guarda o robo
        apitaria o dia inteiro para conversas que nao sao com ele. Com a janela
        aberta, o que acabou de fechar e quase certamente a pergunta.

        Quem pergunta tudo de uma vez ("Atlas, quantos alunos tem?") nao ouve
        este sinal: a janela so abre quando o nome vem sozinho. Nesse caso o
        aviso e a propria resposta, que chega logo.
        """
        if self.conversa is None or not self.conversa.aberta():
            return
        try:
            self.speaker.sinalizar(sinal.ouvi())
            self.aviseiDoFim = True
            logger.info("sinal: terminei de ouvir")
        except Exception as exc:
            logger.debug("nao consegui tocar o sinal de fim de escuta: %s", exc)

    def perguntarSeFicouNoAr(self) -> None:
        """Diz "Oi?" se chamarem o nome e a pergunta nao vier.

        Ser chamada e nao responder nada parece robo quebrado — e quem chamou
        repete o nome, em vez de perguntar. Um "Oi?" fecha esse silencio.
        """
        frase = self.settings.hearing.respostaAoChamado.strip()
        if not frase:
            return

        self.cancelarPergunta()
        timer = threading.Timer(
            self.settings.hearing.esperaDoChamadoS,
            self.dizerOi,
            args=(frase,),
        )
        timer.daemon = True
        self.chamado = timer
        timer.start()

    def cancelarPergunta(self) -> None:
        if self.chamado is not None:
            self.chamado.cancel()
            self.chamado = None

    def dizerOi(self, frase: str) -> None:
        # A pergunta pode ter chegado enquanto o relogio corria; responder
        # "Oi?" por cima dela seria falar junto com quem perguntou.
        if self.assistant.isBusy or not self.speaker.waitUntilIdle(0):
            return
        if getattr(self.ears, "falando", False):
            self.perguntarSeFicouNoAr()  # ainda esta perguntando
            return
        try:
            self.assistant.sayDirectly(frase)
        except Exception as exc:
            logger.debug("nao consegui responder ao chamado: %s", exc)

    def shutdown(self) -> None:
        """Encerra tudo na ordem inversa da criacao."""
        logger.debug("encerrando aplicacao")
        self.cancelarPergunta()
        self.cancelarDestravamento()
        if self.controle is not None:
            self.controle.fechar()
            self.controle = None
        if self.telemetria is not None:
            self.telemetria.fechar()
            self.telemetria = None
        if self.ears is not None:
            self.ears.close()
        self.assistant.close()
        self.speaker.close()

    def __enter__(self) -> Application:
        return self

    def __exit__(
        self,
        excType: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.shutdown()

    # -- modos de execucao -------------------------------------------------
    def runChat(self) -> None:
        """Somente terminal: sem janela, sem pygame."""
        self.start()
        console = ConsoleChat(self.assistant, self.bus)
        try:
            console.run()
        finally:
            self.shutdown()

    def runFace(self) -> None:
        """A face animada, sem chat no terminal.

        Aquece assim mesmo. Antes nao aquecia — sem entrada de texto nao havia
        conversa a preparar —, mas hoje ha: a pagina do celular conversa, e e
        justamente por ela que alguem fala com o robo instalado. Sem aquecer, a
        primeira pergunta feita ali pagaria os segundos de carregar o modelo e
        ler a persona (ver `OllamaClient.warm_up`), que e o custo que este
        projeto passou a pagar no arranque de proposito.
        """
        # A face primeiro: ela so guarda os avisos publicados depois de nascer, e
        # a falta do microfone e dita uma vez so, as vezes ainda no arranque.
        face = FaceApp(
            self.settings.face,
            self.bus,
            envelope=self.envelope,
            hearingLevel=self.nivelDoOuvido,
        )
        self.start()
        try:
            face.run()
        finally:
            self.shutdown()

    def runInteractive(self) -> None:
        """Face na thread principal e chat de texto em segundo plano."""
        if not self.settings.face.enabled:
            self.runChat()
            return

        face = FaceApp(
            self.settings.face,
            self.bus,
            envelope=self.envelope,
            hearingLevel=self.nivelDoOuvido,
        )
        self.start()
        console = ConsoleChat(self.assistant, self.bus)

        # Fechar a janela deve encerrar o chat, e vice-versa.
        self.bus.subscribe(stopOnShutdown(face), eventType=Shutdown)

        console.startBackground()
        try:
            face.run()
        finally:
            console.stop()
            self.shutdown()


#: Aproximacao de tokens a partir de caracteres. Nao vale contar de verdade
#: aqui: exigiria carregar o tokenizador do modelo no arranque, e a conta so
#: precisa acertar a ordem de grandeza.
#:
#: 3,7 e o que este texto de fato deu, e nao a regra de bolso de 4: a persona
#: de 7198 caracteres virou ~1950 tokens no `gemma3:1b` (o Ollama registrou
#: 1968 com a pergunta junto). Portugues com acento rende menos caractere por
#: token que ingles, e usar 4 subestimava o prompt em quase 10% — justo na
#: direcao que faz o aviso nao aparecer.
_CARACTERES_POR_TOKEN = 3.7

#: Quantos tokens de prompt o robo le por segundo quando o cache esta frio.
#: Medido neste Pi 5 com o `gemma3:1b`, nas tres marcas que o Ollama registra:
#: 39, 34 e 32 tokens/s. Numa maquina de mesa e uma ordem de grandeza mais
#: rapido, e por isso o aviso so vale a pena onde ele doi.
_TOKENS_POR_SEGUNDO_NO_PI = 35.0
_TOKENS_POR_SEGUNDO_NO_RESTO = 600.0

#: A partir de quantos segundos de leitura a persona vira o problema.
#:
#: Trinta, e nao quinze: num Pi qualquer prompt custa cerca de um segundo por
#: 35 tokens quando o cache esfria, e ate uma persona modesta de ~500 tokens
#: gasta quinze. Avisar sobre ela seria avisar sempre, e um aviso que aparece
#: sempre ensina a ser ignorado. Trinta segundos ja e o dobro do normal — ali a
#: persona virou de fato a coisa mais cara do arranque.
#:
#: Para o caso comum, a resposta certa nao e encurtar a persona: e nao deixar o
#: cache esfriar. Ver `KEEP_ALIVE_EM_USO` em `llm/fallback.py`.
_SEGUNDOS_QUE_PREOCUPAM = 30.0


def conferirOTamanhoDaPersona(prompt: str, llm: LLMSettings) -> None:
    """Avisa quando ler a persona custa mais que responder.

    Um prompt grande nao da erro: da **lentidao**, e de um jeito que nao aponta
    para ele. Cada vez que o cache do modelo esfria, o prompt inteiro e relido
    antes de a resposta comecar. Medido neste robo, com 1968 tokens:

        prompt processing  512/1968   39 tokens/s
        [GIN] 500 | 1m0s | POST "/api/chat"

    Sessenta segundos sem chegar ao primeiro token. Quem investiga isso olha o
    modelo, a rede e a voz — tudo menos o arquivo de texto da personalidade.
    Esta linha e para o log dizer de uma vez.

    O aviso e sobre **tempo**, e nao sobre fracao da janela: a mesma persona
    que trava um Raspberry Pi passa despercebida numa maquina de mesa, e um
    aviso que aparece nas duas ensina a ignora-lo.
    """
    tokens = int(len(prompt) / _CARACTERES_POR_TOKEN)
    taxa = _TOKENS_POR_SEGUNDO_NO_PI if isArm() else _TOKENS_POR_SEGUNDO_NO_RESTO
    segundos = tokens / taxa

    # Nao cabe junto com a resposta: o Ollama passa a deslocar a janela no meio
    # da geracao, que e caro e piora o texto.
    transborda = tokens + llm.maxTokens > llm.numCtx

    if segundos < _SEGUNDOS_QUE_PREOCUPAM and not transborda:
        logger.debug("persona ocupa ~%d tokens de %d", tokens, llm.numCtx)
        return

    logger.warning(
        "a persona ocupa ~%d dos %d tokens de contexto. Cada vez que o cache do "
        "modelo esfriar, le-la custa ~%.0fs antes da primeira palavra da "
        "resposta%s — encurtar persona/%s.md e o que mais acelera este robo.",
        tokens,
        llm.numCtx,
        segundos,
        ", e ela nao cabe junto com a resposta" if transborda else "",
        llm.persona,
    )


def stopOnShutdown(face: FaceApp):
    def handler(_: Event) -> None:
        face.requestStop()

    return handler
