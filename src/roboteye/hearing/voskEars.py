"""Escuta com Vosk — reconhecimento offline, em português, **enquanto a pessoa fala**.

A diferença para o Whisper não é o tamanho do modelo: é *quando* o
reconhecimento acontece.

O Whisper é encoder-decoder e precisa da frase inteira antes de começar. Medido
neste robô, o modelo `base` transcreve a 0,59x do tempo real — numa pergunta de
três segundos são **quase dois segundos de silêncio** depois de a pessoa parar
de falar, antes de o modelo de linguagem sequer receber o texto.

O Vosk é Kaldi e decodifica bloco a bloco, conforme o áudio chega. Quando a
pessoa para de falar, a transcrição **já está pronta**: `AcceptWaveform` devolve
`True` e o texto sai junto. O que sobra é o custo de fechar o último bloco.

O preço está registrado no `whisperEars.py`, e é real — a mesma frase, no mesmo
microfone:

    Vosk (modelo pequeno, 52 MB)   "quanto os alunos pena"
    Whisper base                   "Atlas, quantos alunos tem o curso de
                                    engenharia de computacao?"

Por isso os dois continuam no repositório e a troca é uma variável de ambiente
(`ROBOTEYE_HEARING_BACKEND`). Este arquivo escolhe resposta rápida; o outro
escolhe entender direito. Qual dos dois serve depende de quem está falando com o
robô e de quanto silêncio quem pergunta aguenta.

**O fim da frase quem detecta é o Vosk.** Não há detector de silêncio aqui:
`AcceptWaveform` devolve `True` quando a pessoa terminou, e é esse o sinal que
fecha a frase. Um detector próprio, por energia, seria pior justamente no ponto
que importa — cortaria a fala nas pausas de quem está pensando.

**O robô não pode ouvir a si mesmo.** O microfone está a centímetros da
caixinha: sem pausar a escuta enquanto a Atlas fala, ela transcreve a própria voz
e responde a si mesma, em laço. Quem pausa e retoma é o `Application`, que já
recebe `SpeechStarted` e `SpeechFinished` pelo barramento.

**Duas coisas aqui não são zelo defensivo — são defeitos que já aconteceram**, e
por isso a captura reusa o que o `microfone.py` aprendeu:

- *a placa manda na taxa.* Este módulo abria direto em 16 kHz. A placa deste robô
  (C-Media, USB) só grava a 44,1 e 48 kHz, e com `dsnoop` no caminho nem anuncia
  16 kHz — a abertura morria com `Invalid sample rate` e o robô subia sem
  ouvidos. Agora a taxa é negociada e a conversão é feita aqui;
- *o dispositivo some e volta com outro número.* Sem reabrir, o PortAudio fica
  girando no `poll` do ALSA sobre um dispositivo que não existe mais: um núcleo
  a 100%, o robô surdo, e nada no log. Ver `SEM_AUDIO_S`.
"""

from __future__ import annotations

import contextlib
import json
import queue
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from roboteye.hearing.base import HearingError, Transcricao
from roboteye.hearing.ganho import VigiaDoEstouro
from roboteye.hearing.microfone import (
    BLOCO,
    SEM_AUDIO_S,
    TAXA,
    CapturaParou,
    Insistencia,
    negociarTaxa,
    reduzir,
)
from roboteye.hearing.nome import DetectorDoNome, NomeNoParcial
from roboteye.hearing.zumbido import FiltroDeRede, VigiaDoZumbido
from roboteye.loggingSetup import getLogger
from roboteye.speech.placas import placas

logger = getLogger(__name__)

#: Quanto o `float32` do PortAudio vale em `int16`, que é o que o Vosk lê.
ESCALA_INT16 = 32767.0

#: Silêncio empurrado ao reconhecedor antes de a fala poder começar.
#:
#: **O Vosk não reconhece a primeira palavra se o áudio começa nela.** Medido
#: aqui, a mesma frase sintetizada, com e sem meio segundo de silêncio na
#: frente:
#:
#:     "Atlas"                            ""    →  "atlas"
#:     "Atlas, quanto e dois mais dois?"  "quanto e dois mais dois"
#:                                        →  "atlas quanto e dois mais dois"
#:
#: O decodificador precisa de alguns quadros para fixar o contexto acústico e a
#: adaptação de ivector; sem eles, come o começo. Numa sala isso não aparece,
#: porque silêncio é o que mais chega ao microfone — **mas aparece ao retomar
#: depois de a Atlas falar**, que é justo quando a pessoa vai perguntar. E a
#: palavra comida seria o nome dela: o robô ouviria a pergunta inteira e
#: concluiria que não era com ele.
SILENCIO_DE_PARTIDA_S = 0.5

#: O que o Vosk escreve quando ouve ruído com jeito de fala (fone `spn`).
#:
#: Não é palavra: é o modelo dizendo "tinha som aqui". Medido no banco de
#: testes (`scripts/escuta-treino/`), o modelo grande punha um `[unk]` no fim
#: de quase toda frase — e o modelo de linguagem recebia "que horas são unk".
#: Cada modelo grafa de um jeito: no Pi, o grande sai `<UNK>`.
RUIDO = {"[unk]", "<unk>"}


def limparTexto(texto: str) -> str:
    """Tira as marcas de ruído do que o Vosk reconheceu."""
    return " ".join(p for p in texto.split() if p.lower() not in RUIDO)


def confiancaMedia(resultado: dict) -> float | None:
    """Média do `conf` das palavras, sem as marcas de ruído; None se não veio."""
    notas = [
        palavra["conf"]
        for palavra in resultado.get("result", [])
        if "conf" in palavra and palavra.get("word", "").lower() not in RUIDO
    ]
    return sum(notas) / len(notas) if notas else None


#: De quantos em quantos blocos de 30 ms perguntar o que o Vosk já entendeu.
#:
#: Cada pergunta refaz a busca da melhor frase, e no Pi a CPU é disputada. A cada
#: 90 ms o nome espera no máximo 60 a mais, dentro da meta de reagir em 300.
PARCIAL_A_CADA = 3


class VoskEars:
    """Ouve o microfone e devolve o que foi dito, em português."""

    name = "vosk"

    def __init__(
        self,
        modelPath: Path,
        *,
        device: str | int | None = None,
        taxa: int = TAXA,
        medirConfianca: bool = False,
        resolver: Callable[[], str | int | None] | None = None,
        palavra: str = "",
        criarDetector: Callable[[VoskEars], DetectorDoNome] | None = None,
    ) -> None:
        self.modelPath = modelPath
        self.device = device
        #: Procura o microfone de novo quando a lista de placas muda.
        self.resolver = resolver
        self.geracao = placas.geracao
        self.insistencia = Insistencia()
        self.vigia = VigiaDoZumbido()
        self.queixasDoGanho: set[str] = set()
        self.aoTerZumbido: Callable[[], None] | None = None
        self.taxa = taxa
        #: Pede ao Vosk a confianca de cada palavra. Desligado ate ser medido no
        #: Pi com audio real: o custo cai no fechamento da frase.
        self.medirConfianca = medirConfianca
        self.model = None
        self.blocos: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        self.pausado = threading.Event()
        self.fechado = threading.Event()
        self.callbackFimFrase: Callable[[], None] | None = None
        #: Quem percebe o nome no meio da frase, e quem avisar.
        self.detector = (
            criarDetector(self) if criarDetector else NomeNoParcial(lambda: self.parcial, palavra)
        )
        self.callbackNome: Callable[[], None] | None = None
        self.callbackSumiu: Callable[[], None] | None = None
        #: Se quem espera o nome ja foi avisado nesta frase.
        self.aviseiDoNome = False
        #: O que o Vosk ja entendeu da frase que ainda nao fechou.
        self.parcial = ""
        #: RMS do ultimo bloco do microfone, para a face mostrar que esta ouvindo.
        #: Escrito pela thread de audio e lido pela da face sem cadeado: e um
        #: float so, trocado inteiro, e um quadro atrasado nao se ve.
        self.nivel = 0.0

    # -- ciclo de vida -----------------------------------------------------
    def warmUp(self) -> None:
        """Carrega o modelo do disco.

        Custa alguns segundos num cartão SD, e paga-se uma vez no arranque em vez
        de na primeira pergunta de quem chegou perto do robô.
        """
        if self.model is not None:
            return
        try:
            from vosk import Model, SetLogLevel

            # O Vosk fala muito no stderr durante o carregamento, e nada disso
            # interessa a quem está lendo o log do robô.
            SetLogLevel(-1)
            self.model = Model(str(self.modelPath))
        except Exception as exc:
            # Amplo de propósito: um modelo que não carrega deixa o robô sem
            # ouvidos, não sem robô. `escutar` avisa depois, com o caminho.
            logger.warning("nao consegui carregar o modelo de escuta: %s", exc)

    def close(self) -> None:
        self.fechado.set()
        # Destrava quem estiver esperando um bloco que não virá mais.
        with contextlib.suppress(queue.Full):
            self.blocos.put_nowait(None)

    def pausar(self) -> None:
        if not self.pausado.is_set():
            logger.debug("escuta pausada (a Atlas esta falando)")
        self.pausado.set()

    def retomar(self) -> None:
        if self.pausado.is_set():
            logger.debug("escuta retomada")
            # Enquanto pausado nada foi entregue ao reconhecedor, então para ele
            # a fala que vem agora começa no primeiro quadro do universo — e ele
            # comeria o "Atlas". Ver `SILENCIO_DE_PARTIDA_S`.
            self.prepararOOuvido()
        self.pausado.clear()

    def prepararOOuvido(self) -> None:
        """Enfileira o silêncio que dá contexto ao reconhecedor.

        Barato de propósito: alimentar o Vosk enquanto a Atlas fala manteria o
        contexto sozinho, mas gastaria um núcleo decodificando silêncio durante
        toda a resposta — e devolver núcleos enquanto ela pensa foi justamente o
        que tirou o primeiro token de 3300 ms para 200 ms.
        """
        mudo = self.paraInt16(np.zeros(BLOCO, dtype=np.float32))
        for _ in range(int(SILENCIO_DE_PARTIDA_S * TAXA / BLOCO)):
            with contextlib.suppress(queue.Full):
                self.blocos.put_nowait(mudo)

    def aoFecharFrase(self, callback: Callable[[], None] | None) -> None:
        """Registra quem avisar quando uma frase fecha. `None` desliga.

        Aqui o instante é o mesmo em que a transcrição fica pronta — não há a
        espera de quase dois segundos que existe no caminho do Whisper. O aviso
        continua saindo antes do texto ser entregue porque tocar o som primeiro
        é o que faz quem perguntou saber que pode parar de falar.
        """
        self.callbackFimFrase = callback

    def aoOuvirONome(self, callback: Callable[[], None] | None) -> None:
        """Registra quem avisar assim que o nome aparece, com a frase ainda aberta."""
        self.callbackNome = callback

    def aoSumirONome(self, callback: Callable[[], None] | None) -> None:
        """Registra quem desfaz a reacao, se a frase do nome acabar em nada."""
        self.callbackSumiu = callback

    @property
    def falando(self) -> bool:
        """Se ha uma frase no meio."""
        return bool(self.parcial)

    @property
    def soPeloSom(self) -> bool:
        """Se o nome veio so do som, sem o Vosk o escrever. Ver `nomeSom.py`."""
        return getattr(self.detector, "soPeloSom", False)

    def aoMudarMicrofone(self, callback: Callable[[bool], None] | None) -> None:
        """Registra quem avisar quando o microfone falta e quando ele volta."""
        self.insistencia.aoMudar = callback

    def aoOuvirZumbido(self, callback: Callable[[], None] | None) -> None:
        """Registra quem avisar quando o microfone só entrega ruído da rede."""
        self.aoTerZumbido = callback

    # -- escuta ------------------------------------------------------------
    def escutar(self) -> Iterator[Transcricao]:
        """Produz cada frase reconhecida, até ser fechado.

        Reabre o dispositivo sozinha quando ele para de entregar áudio, com
        espera que dobra a cada tentativa. Mesma razão do `Microfone.frases()`:
        a placa USB deste robô se desconecta e volta com outro número.
        """
        self.warmUp()
        if self.model is None:
            raise HearingError(
                f"modelo de escuta ausente em {self.modelPath} "
                "(rode: ./scripts/baixar-modelo-escuta.sh --vosk)"
            )

        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise HearingError(f"escuta indisponivel: {exc}") from exc

        while not self.fechado.is_set():
            try:
                yield from self.umaCaptura(sd)
                if not placas.atender():
                    return  # saiu limpo: alguém chamou `close()`
                self.descartarPendentes()
                continue
            except CapturaParou as motivo:
                espera = self.insistencia.caiu(f"parou de entregar audio: {motivo}")
            except HearingError as exc:
                # A placa pode chegar depois: o robô liga sem ela e alguém a
                # pluga. Desistir aqui o deixava surdo até reiniciar.
                espera = self.insistencia.caiu(str(exc), abrindo=True)
            except Exception as exc:
                espera = self.insistencia.caiu("falha inesperada na captura", erro=exc)

            if self.fechado.is_set():
                return
            # O que ficou na fila é de antes da queda: entregá-lo agora colaria
            # um pedaço de frase velha no começo da próxima.
            self.descartarPendentes()
            # E não um `sleep`: encerrar o robô não pode esperar 15 s por isto.
            if placas.aguardar(espera, self.fechado.wait):
                self.insistencia.recomecar()
            if self.fechado.is_set():
                return
            placas.refazer()

    def descartarPendentes(self) -> None:
        with contextlib.suppress(queue.Empty):
            while True:
                self.blocos.get_nowait()

    def umaCaptura(self, sd) -> Iterator[Transcricao]:
        """Uma sessão de captura, do `open` até o dispositivo parar."""
        from vosk import KaldiRecognizer

        filtro = FiltroDeRede(self.taxa)
        estouro = VigiaDoEstouro(self.queixasDoGanho)

        def alimentar(entrada, quadros, tempo, status) -> None:
            if status:
                logger.debug("microfone reclamou: %s", status)
            self.insistencia.chegouAudio = True
            bruto = reduzir(entrada[:, 0], fator)
            # Também na pausa: parado, o filtro voltaria com um estalo de zumbido.
            bloco = filtro.aplicar(bruto)
            # Descartar enquanto pausado é o que impede o robô de transcrever a
            # própria voz — e também esvazia a fila, para ele não processar, ao
            # retomar, tudo o que disse enquanto falava.
            if self.pausado.is_set():
                self.nivel = 0.0
                estouro.esquecer()
                return
            # Como veio da placa: a conversão e o filtro escondem o corte.
            estouro.medir(entrada[:, 0], taxa)
            if self.vigia.medir(bruto, bloco, self.taxa) and self.aoTerZumbido is not None:
                self.aoTerZumbido()
            # Depois do filtro: e o nivel da voz, nao do ronco da sala.
            self.nivel = float(np.sqrt(np.mean(bloco * bloco))) if bloco.size else 0.0
            # Fila cheia significa que o reconhecimento ficou para trás; perder
            # um bloco (30 ms) é melhor que travar a captura do microfone, e o
            # Vosk atravessa a falta sem perceber.
            with contextlib.suppress(queue.Full):
                self.blocos.put_nowait(self.paraInt16(bloco))

        with placas.usando():
            if self.resolver is not None and self.geracao != placas.geracao:
                self.geracao = placas.geracao
                self.device = self.resolver()
            taxa, fator = negociarTaxa(sd, self.device)
            reconhecedor = KaldiRecognizer(self.model, self.taxa)
            if self.medirConfianca:
                reconhecedor.SetWords(True)
            yield from self.gravar(sd, taxa, fator, reconhecedor, alimentar)

    def gravar(
        self, sd, taxa: int, fator: int, reconhecedor, alimentar: Callable
    ) -> Iterator[Transcricao]:
        with sd.InputStream(
            samplerate=taxa,
            blocksize=BLOCO * fator,
            device=self.device,
            dtype="float32",
            channels=1,
            callback=alimentar,
        ):
            # Também na abertura: quem fala assim que o robô sobe não teria
            # silêncio nenhum antes da primeira palavra.
            self.prepararOOuvido()
            logger.info("escutando pelo microfone (vosk, decodificando enquanto voce fala)")
            try:
                yield from self.reconhecer(reconhecedor)
            finally:
                self.esquecerONome()  # o microfone caiu com a frase no meio

    @staticmethod
    def paraInt16(bloco: np.ndarray) -> bytes:
        """`float32` de -1..1 para os bytes `int16` que o Vosk lê.

        O corte antes da conversão não é decorativo: um pico acima de 1,0 vira,
        sem ele, um número negativo ao transbordar o `int16` — um estalo no meio
        da fala, bem onde o reconhecimento mais precisa de sinal limpo.
        """
        limitado = np.clip(bloco, -1.0, 1.0)
        return (limitado * ESCALA_INT16).astype(np.int16).tobytes()

    def reconhecer(self, reconhecedor) -> Iterator[Transcricao]:
        """Alimenta o Vosk e entrega cada frase que ele fecha."""
        ultimoBloco = time.monotonic()
        self.fecharParcial()
        semParcial = 0
        while not self.fechado.is_set():
            if placas.chamando(olhar=not self.pausado.is_set()):
                return  # a lista precisa ser refeita: ver `atender`
            try:
                bloco = self.blocos.get(timeout=0.5)
            except queue.Empty:
                # Enquanto pausado não chega bloco nenhum de propósito — contar
                # esse tempo como dispositivo morto reabriria o microfone toda
                # vez que a Atlas falasse por mais de três segundos.
                if self.pausado.is_set():
                    self.insistencia.conferir()
                    ultimoBloco = time.monotonic()
                    continue
                if time.monotonic() - ultimoBloco > SEM_AUDIO_S:
                    raise CapturaParou(f"nada ha {SEM_AUDIO_S:.0f}s") from None
                continue
            if bloco is None:
                return
            ultimoBloco = time.monotonic()
            self.insistencia.conferir()

            inicio = time.perf_counter()
            if not reconhecedor.AcceptWaveform(bloco):
                semParcial += 1
                if semParcial >= PARCIAL_A_CADA:
                    semParcial = 0
                    self.parcial = limparTexto(
                        json.loads(reconhecedor.PartialResult()).get("partial", "")
                    )
                if self.detector.ouvir(bloco) and not self.pausado.is_set():
                    self.aviseiDoNome = True
                    self.avisar(self.callbackNome)
                continue
            self.fecharParcial()
            resultado = json.loads(reconhecedor.Result())
            texto = limparTexto(resultado.get("text", ""))
            if not texto:
                self.esquecerONome()
                continue
            self.aviseiDoNome = False  # quem recebe a frase decide o resto
            # O som de "terminei de ouvir" sai antes de a frase ser entregue: é
            # o instante em que quem perguntou pode parar de falar.
            self.avisar(self.callbackFimFrase)
            # Só o tempo do último bloco entra na medida: é o custo real de fechar a
            # frase, e a diferença toda para o Whisper, que mede a frase inteira.
            ms = (time.perf_counter() - inicio) * 1000.0
            logger.info("frase fechada pelo vosk em %.0f ms", ms)
            yield Transcricao(texto=texto, ms=ms, confiancaPalavras=confiancaMedia(resultado))

    def fecharParcial(self) -> None:
        self.parcial = ""
        self.detector.recomecar()

    def esquecerONome(self) -> None:
        """O nome apareceu no parcial, e nenhuma frase veio atras dele."""
        if self.aviseiDoNome:
            self.aviseiDoNome = False
            self.avisar(self.callbackSumiu)

    def avisar(self, callback: Callable[[], None] | None) -> None:
        """Toca quem quis ser avisado, sem deixar o aviso derrubar a escuta."""
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            # Um aviso que falha não pode custar a frase que acabou de ser
            # reconhecida: ela é o motivo de tudo isto existir.
            logger.debug("aviso da escuta falhou: %s", exc)
