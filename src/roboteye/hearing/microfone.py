"""Captura do microfone, cortada em frases.

O Vosk sabia dizer sozinho quando a pessoa parou de falar; o Whisper não — ele
transcreve um trecho pronto e não tem opinião sobre onde o trecho começa. Alguém
precisa decidir isso, e é este módulo.

A regra é a mais simples que funciona: **começa a gravar quando o som sobe, para
quando o silêncio dura o bastante.** Nada de modelo de detecção de voz — um
limiar de energia com um pouco de paciência resolve o caso real (uma pessoa
falando perto de um microfone) sem trazer outra dependência para um robô que já
divide quatro núcleos.

Três detalhes decidem se isso funciona ou irrita:

- **o silêncio precisa ser longo o suficiente para caber uma vírgula.** Cortar em
  400 ms parece rápido e transforma "Atlas, quantos alunos tem?" em duas frases
  pela metade;
- **o começo da fala não pode ser perdido.** Quando o som sobe, a primeira
  sílaba já passou — por isso um pedaço do que veio antes é guardado e vai junto;
- **o ruído da sala não pode virar pergunta.** Trechos curtos demais são
  descartados sem chegar ao reconhecimento.

**O zumbido precisa sair antes de medir qualquer coisa.** Medido no robô: a
energia entre 20 e 150 Hz chegava a ser 40 vezes maior que a da banda da voz —
zumbido da rede elétrica e do próprio dongle USB, não som da sala. Ele domina o
RMS, e o efeito prático é que fala e silêncio medem exatamente igual (1,00x de
separação): nenhum limiar consegue distinguir os dois, e o robô fica surdo com o
microfone funcionando. O filtro é o de `zumbido.py`, e de quebra ele limpa o que
vai para o reconhecimento.

**A placa manda na taxa.** O reconhecimento pede 16 kHz, e nem toda placa grava
nessa taxa: a C-Media deste robô só faz 44,1 e 48 kHz. Normalmente o `plug` do
ALSA converteria, mas com `dsnoop` no caminho — necessário para a caixinha e o
microfone dividirem a mesma placa — ele deixa de anunciar 16 kHz, e a abertura
morre com `Invalid sample rate`. Em vez de depender da configuração do sistema
acertar isso, o microfone abre na taxa que a placa aceitar e converte no código.

**O limiar não pode ser um número fixo.** Foi, e não funcionou: o ruído de fundo
medido no robô de produção (0,042) era o dobro do limiar escolhido no escritório
(0,02), então o silêncio da sala contava como fala. O robô gravava trechos de 15
segundos sem ninguém falando, transcrevia nada e ocupava a CPU o tempo todo. Cada
sala tem um ruído, cada microfone tem um ganho — então o limiar é medido no
arranque, a partir do próprio ambiente.
"""

from __future__ import annotations

import contextlib
import logging
import math
import queue
import time
from collections import deque
from collections.abc import Callable, Iterator

import numpy as np

from roboteye.hearing.base import HearingError
from roboteye.hearing.ganho import VigiaDoEstouro
from roboteye.hearing.zumbido import FiltroDeRede, VigiaDoZumbido
from roboteye.loggingSetup import getLogger
from roboteye.speech.placas import placas

logger = getLogger(__name__)

#: Taxa que os modelos de reconhecimento esperam.
TAXA = 16000

#: Tamanho do bloco lido do microfone: 30 ms. É a resolução com que o silêncio é
#: medido, e o que define quão fino dá para cortar.
BLOCO = 480

#: Quantos blocos seguidos acima do limiar contam como "ainda falando".
#:
#: Um bloco solto nao conta, e essa e a diferenca entre uma frase que fecha e
#: uma que nao fecha. Zerar a contagem de silencio a cada bloco isolado parece
#: inofensivo ate a voz de quem fala ficar perto do limiar: as silabas cruzam,
#: as pausas nao, e a contagem de silencio nunca chega ao fim. Visto no robo —
#: uma pergunta curta virou uma captura de 15 segundos, o teto, com o
#: reconhecimento descartando 10 deles como nao-fala:
#:
#:     Processing audio with duration 00:15.000
#:     VAD filter removed 00:10.288 of audio
#:
#: Quinze segundos de espera antes de a transcricao sequer comecar. Dois blocos
#: seguidos (60 ms) e pouco para atrapalhar uma silaba de verdade e o bastante
#: para um estalo, uma respiracao ou um pico do ar-condicionado nao segurarem a
#: gravacao aberta.
VOZ_PARA_CONTINUAR = 2

#: Quanto tempo sem **nenhum** bloco significa que a captura morreu.
#:
#: Sala quieta também produz bloco: silêncio é áudio de energia baixa, não
#: ausência de áudio. A 30 ms por bloco chegam uns 33 por segundo, e três
#: segundos de nada só acontecem quando o dispositivo parou de entregar — foi
#: o que aconteceu no robô quando a placa USB se desconectou e voltou com outro
#: número (`usb 1-1: USB disconnect` no `dmesg`). A partir dali o PortAudio
#: ficava girando no `poll` do ALSA sobre um dispositivo que não existia mais:
#: um núcleo inteiro a 100%, o robô surdo, e **nada** no log dizendo isso.
SEM_AUDIO_S = 3.0

#: Espera antes de tentar reabrir, e o teto dela. Dobra a cada tentativa: um
#: dispositivo que sumiu de vez não deve virar um laço de reabertura a cada
#: segundo pelo resto do dia.
ESPERA_INICIAL_S = 1.0
ESPERA_MAXIMA_S = 15.0


class CapturaParou(Exception):
    """O dispositivo deixou de entregar áudio.

    Quem trata é o laço de supervisão de quem abriu a captura — `frases()` aqui,
    `escutar()` no `voskEars`. Os dois motores de escuta abrem o mesmo
    microfone e sofrem a mesma desconexão, então a exceção mora aqui, junto das
    constantes que definem quando ela é levantada.
    """


#: Nome antigo, de quando só o Whisper passava por aqui.
capturaParou = CapturaParou


class Insistencia:
    """Quanto esperar entre as tentativas de abrir o microfone, e o que logar.

    O log ganha uma linha quando a escuta cai e outra quando volta. Um robô que
    fica a noite sem placa tentaria milhares de vezes, e uma linha por tentativa
    esconderia todo o resto.
    """

    def __init__(self) -> None:
        self.espera = ESPERA_INICIAL_S
        self.caida = False
        #: Escrito pela thread do áudio: chegou som nesta abertura. Abrir não
        #: basta como prova, porque uma placa ruim abre e não entrega nada.
        self.chegouAudio = False
        #: Avisado uma vez quando falta microfone, e outra quando ele volta.
        self.aoMudar: Callable[[bool], None] | None = None
        self.avisei = False

    def avisar(self, ok: bool) -> None:
        if self.avisei is ok and self.aoMudar is not None:
            self.aoMudar(ok)
        self.avisei = not ok

    def caiu(self, motivo: str, *, erro: Exception | None = None, abrindo: bool = False) -> float:
        """Anota uma falha e devolve quanto esperar antes da próxima tentativa.

        `abrindo` diz que nem abriu. Um microfone que só engasgou volta na
        tentativa seguinte, e por isso não merece aviso na tela.
        """
        self.conferir()
        if abrindo or self.caida:
            self.avisar(False)
        self.chegouAudio = False
        nivel = logging.DEBUG if self.caida else logging.WARNING
        logger.log(nivel, "sem microfone (%s); sigo tentando", motivo, exc_info=erro)
        self.caida = True
        espera = self.espera
        self.espera = min(espera * 2.0, ESPERA_MAXIMA_S)
        return espera

    def recomecar(self) -> None:
        """Uma placa entrou ou saiu: vale tentar depressa de novo."""
        self.espera = ESPERA_INICIAL_S

    def conferir(self) -> None:
        """Se o som voltou a chegar, a próxima queda recomeça da espera curta."""
        if not self.chegouAudio:
            return
        self.espera = ESPERA_INICIAL_S
        self.avisar(True)
        if self.caida:
            self.caida = False
            logger.info("o microfone voltou")


def negociarTaxa(sd, device: str | int | None, *, bloco: int = BLOCO) -> tuple[int, int]:
    """Descobre em que taxa dá para gravar, e de quanto é a conversão.

    Só taxas múltiplas de 16 kHz entram na lista: a conversão vira uma média de
    N amostras, exata e barata. Uma taxa qualquer exigiria reamostragem de
    verdade, e nenhuma placa comum obriga a isso.

    **Isto não é zelo defensivo.** A placa deste robô (C-Media, USB) grava só a
    44,1 e 48 kHz, e com `dsnoop` no caminho — necessário para a caixinha e o
    microfone dividirem a mesma placa — ela deixa de anunciar 16 kHz. Abrir
    direto na taxa que o reconhecimento pede morre com `Invalid sample rate`, e
    o robô sobe sem ouvidos.

    É módulo e não método porque os dois motores de escuta precisam: o Whisper
    pelo `Microfone`, o Vosk direto. Um deles ficou sem isso por um tempo, e o
    efeito foi exatamente esse — o microfone não abria.
    """
    for taxa in (TAXA, 32000, 48000):
        fator = taxa // TAXA
        try:
            with sd.InputStream(
                samplerate=taxa,
                blocksize=bloco * fator,
                device=device,
                dtype="float32",
                channels=1,
            ):
                pass
        except Exception:
            continue
        if fator > 1:
            logger.info("o microfone grava a %d Hz; convertendo para %d", taxa, TAXA)
        return taxa, fator

    raise HearingError("o microfone nao grava em nenhuma taxa util (16000, 32000 ou 48000 Hz)")


def reduzir(bloco: np.ndarray, fator: int) -> np.ndarray:
    """Converte para 16 kHz tirando a média de cada grupo de `fator` amostras.

    Média, e não descarte de amostras: descartar rebate as frequências altas
    para dentro da fala, e o reconhecimento piora justamente nas vozes agudas —
    as das crianças, que são quem vai falar com este robô.
    """
    if fator <= 1:
        return bloco
    n = (len(bloco) // fator) * fator
    return bloco[:n].reshape(-1, fator).mean(axis=1)


class Microfone:
    """Escuta e entrega um trecho de áudio por frase falada."""

    def __init__(
        self,
        *,
        device: str | int | None = None,
        limiar: float | None = None,
        silencioS: float = 0.8,
        minimoS: float = 0.4,
        maximoS: float = 10.0,
        resolver: Callable[[], str | int | None] | None = None,
    ) -> None:
        self.device = device
        #: Procura o microfone de novo quando a lista de placas muda.
        self.resolver = resolver
        self.geracao = placas.geracao
        self.insistencia = Insistencia()
        #: Acima disto conta como fala. None faz medir a sala no arranque.
        self.limiar = limiar if limiar is not None else 0.0
        self.calibrar = limiar is None
        #: O ganho desceu, e o limiar medido antes ficou alto demais. Um limiar
        #: escolhido na configuração não é remedido.
        self.remedir = False
        self.limiarFixo = limiar is not None
        #: Silêncio que fecha a frase. Ver o comentário sobre a vírgula.
        self.silencio = int(silencioS * TAXA / BLOCO)
        #: Curto demais é ruído — uma porta, uma cadeira, uma tosse.
        self.minimo = int(minimoS * TAXA / BLOCO)
        #: Teto de segurança: sem ele, um ruído contínuo (um ventilador ligando)
        #: gravaria para sempre e nada seria transcrito. Bater nele é sinal de
        #: que algo está errado — ninguém faz uma pergunta de dez segundos a um
        #: robô —, e por isso ele avisa no log quando acontece.
        self.maximo = int(maximoS * TAXA / BLOCO)
        #: O que veio antes de o som subir. 300 ms bastam para a primeira sílaba.
        self.antes: deque[np.ndarray] = deque(maxlen=10)

        #: Avisado no instante em que uma frase fecha — antes de transcrever.
        #: Ver `AvisaAoFecharFrase` em `hearing/base.py`.
        self.callbackFimFrase: Callable[[], None] | None = None

        self.filtro = FiltroDeRede(TAXA)
        self.vigia = VigiaDoZumbido()
        self.queixasDoGanho: set[str] = set()
        self.aoTerZumbido: Callable[[], None] | None = None
        self.blocos: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=200)
        self.pausado = False
        self.fechado = False

    def aoFecharFrase(self, callback: Callable[[], None] | None) -> None:
        """Registra quem avisar quando a captura de uma frase termina."""
        self.callbackFimFrase = callback

    def pausar(self) -> None:
        self.pausado = True

    def retomar(self) -> None:
        self.pausado = False

    def fechar(self) -> None:
        self.fechado = True
        with contextlib.suppress(queue.Full):
            self.blocos.put_nowait(None)

    def frases(self) -> Iterator[np.ndarray]:
        """Produz um trecho de áudio por frase falada, até ser fechado.

        Reabre o dispositivo sozinha quando ele para de entregar áudio. Isto não
        é zelo defensivo genérico: a placa USB deste robô se desconecta e volta
        com outro número de dispositivo, e sem reabrir o robô ficava surdo até
        alguém reiniciar o serviço — enquanto queimava um núcleo de CPU no laço
        de `poll` do ALSA. Ver `SEM_AUDIO_S`.
        """
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise HearingError(f"microfone indisponivel: {exc}") from exc

        while not self.fechado:
            try:
                yield from self.umaCaptura(sd)
                if not placas.atender():
                    return  # saiu limpo: alguém chamou `fechar()`
                self.descartarPendentes()
                continue
            except capturaParou as motivo:
                espera = self.insistencia.caiu(f"parou de entregar audio: {motivo}")
            except HearingError as exc:
                # A placa pode chegar depois: o robô liga sem ela e alguém a
                # pluga. Desistir aqui o deixava surdo até reiniciar.
                espera = self.insistencia.caiu(str(exc), abrindo=True)
            except Exception as exc:
                espera = self.insistencia.caiu("falha inesperada na captura", erro=exc)

            if self.fechado:
                return
            # O que ficou na fila é de antes da queda: entregá-lo agora colaria
            # um pedaço de frase velha no começo da próxima.
            self.descartarPendentes()
            if placas.aguardar(espera, self.dormir):
                self.insistencia.recomecar()
            if self.fechado:
                return
            placas.refazer()

    def dormir(self, segundos: float) -> bool:
        time.sleep(segundos)
        return self.fechado

    def descartarPendentes(self) -> None:
        with contextlib.suppress(queue.Empty):
            while True:
                self.blocos.get_nowait()

    def umaCaptura(self, sd) -> Iterator[np.ndarray]:
        """Uma sessão de captura, do `open` até o dispositivo parar."""
        estouro = VigiaDoEstouro(self.queixasDoGanho, self.ganhoBaixou)

        def receber(entrada, quadros, tempo, status) -> None:
            if status:
                logger.debug("microfone reclamou: %s", status)
            self.insistencia.chegouAudio = True
            bloco = reduzir(entrada[:, 0], fator)
            # O filtro entra aqui, antes de tudo: o mesmo áudio limpo é o que
            # alimenta a medição de energia e o reconhecimento. E anda também na
            # pausa: parado, a volta teria um estalo de zumbido.
            limpo = self.filtro.aplicar(bloco)
            # Enquanto a Atlas fala, tudo o que chega é a própria voz dela.
            if self.pausado:
                estouro.esquecer()
                return
            # Como veio da placa: a conversão e o filtro escondem o corte.
            estouro.medir(entrada[:, 0], taxa)
            if self.vigia.medir(bloco, limpo, TAXA) and self.aoTerZumbido is not None:
                self.aoTerZumbido()
            with contextlib.suppress(queue.Full):
                self.blocos.put_nowait(limpo)

        with placas.usando():
            if self.resolver is not None and self.geracao != placas.geracao:
                self.geracao = placas.geracao
                self.device = self.resolver()
            taxa, fator = negociarTaxa(sd, self.device)
            yield from self.gravar(sd, taxa, fator, receber)

    def gravar(self, sd, taxa: int, fator: int, receber: Callable) -> Iterator[np.ndarray]:
        with sd.InputStream(
            samplerate=taxa,
            blocksize=BLOCO * fator,
            device=self.device,
            dtype="float32",
            channels=1,
            callback=receber,
        ):
            if self.calibrar:
                # Uma vez só, e só se der certo. Numa reabertura bem-sucedida,
                # medir de novo esperaria até 20 s a Atlas calar a boca — e a
                # sala é a mesma de dois segundos atrás. Mas uma medição que
                # falhou (dispositivo morto, nenhuma amostra) deixou o limiar no
                # valor de emergência, e esse merece ser refeito.
                self.calibrar = not self.medirASala()
            logger.info("escutando pelo microfone (limiar %.4f)", self.limiar)
            yield from self.cortarEmFrases()

    def avisarQueFechou(self) -> None:
        """Diz a quem quiser ouvir que a captura de uma frase acabou de fechar.

        Falha em silêncio de propósito: isto é aviso, e quem escuta pode estar
        tocando um som. Um erro ali não pode fazer a frase recém-capturada se
        perder — ela é o que a pessoa acabou de dizer.
        """
        if self.callbackFimFrase is None:
            return
        try:
            self.callbackFimFrase()
        except Exception as exc:
            logger.debug("aviso de fim de frase falhou: %s", exc)

    def ganhoBaixou(self) -> None:
        self.remedir = not self.limiarFixo

    def medirASala(self, teto: float = math.inf) -> bool:
        """Escolhe o limiar a partir do ruído que esta sala realmente tem.

        Devolve `False` quando não chegou amostra nenhuma — o limiar fica no
        valor de emergência e quem chamou sabe que precisa medir de novo.

        Fica no dobro e meio do ruído medido: alto o bastante para o ar
        condicionado não virar pergunta, baixo o bastante para uma criança
        falando a um metro passar. O piso existe para uma sala anecoica não
        deixar o limiar em zero, onde qualquer estalo acordaria o robô.

        O limiar não passa do `teto`: ao remedir, alguém pode estar falando.
        """
        # A saudacao de arranque fala justamente agora, e falar pausa a escuta —
        # entao os primeiros segundos nao tem bloco nenhum para medir. Esperar
        # ela terminar e a diferenca entre calibrar com a sala e cair no valor
        # de emergencia, que e baixo demais e faz o robo gravar o proprio
        # silencio o dia inteiro.
        esperou = 0.0
        while self.pausado and esperou < 20.0 and not self.fechado:
            time.sleep(0.2)
            esperou += 0.2
        if esperou:
            logger.debug("esperei %.1fs a Atlas terminar de falar para medir a sala", esperou)
        # O que entrou na fila enquanto ela falava nao serve de amostra.
        with contextlib.suppress(queue.Empty):
            while True:
                self.blocos.get_nowait()

        amostras: list[float] = []
        while len(amostras) < 30:
            try:
                bloco = self.blocos.get(timeout=2.0)
            except queue.Empty:
                break
            if bloco is None:
                break
            amostras.append(float(np.sqrt(np.mean(bloco**2))))

        if not amostras and teto < math.inf:
            return False  # já havia um limiar medido, e ele vale mais que o de emergência
        if not amostras:
            self.limiar = 0.02
            logger.warning("nao consegui medir o ruido da sala; usando 0.02")
            return False

        ruido = float(np.percentile(amostras, 95))
        self.limiar = min(teto, max(0.015, ruido * 2.5))
        logger.info("ruido da sala %.4f; falar comeca em %.4f", ruido, self.limiar)
        return True

    def cortarEmFrases(self) -> Iterator[np.ndarray]:
        falando: list[np.ndarray] = []
        quieto = 0
        #: Blocos acima do limiar em sequência. Ver `VOZ_PARA_CONTINUAR`.
        vozSeguida = 0
        #: Blocos com voz de verdade. E este numero, e nao o tamanho do trecho,
        #: que decide se houve pergunta: o preambulo guardado antes da fala
        #: sozinho ja passaria do minimo, e um estalo de porta viraria pergunta.
        comVoz = 0
        ultimoBloco = time.monotonic()

        while not self.fechado:
            if placas.chamando(olhar=not self.pausado):
                return  # a lista precisa ser refeita: ver `atender`
            try:
                bloco = self.blocos.get(timeout=0.5)
            except queue.Empty:
                if self.pausado:
                    self.insistencia.conferir()
                    # A Atlas está falando, e enquanto ela fala a captura
                    # descarta o que chega — é a própria voz dela. Não há bloco
                    # a esperar, então o relógio do vigia **não pode correr**:
                    # senão toda resposta com mais de três segundos terminava
                    # com uma reabertura do dispositivo que ninguém pediu, e o
                    # robô ficava um segundo surdo justo depois de responder,
                    # que é quando a pessoa costuma emendar a próxima pergunta.
                    ultimoBloco = time.monotonic()
                    continue
                if time.monotonic() - ultimoBloco > SEM_AUDIO_S:
                    raise capturaParou(f"nada ha {SEM_AUDIO_S:.0f}s") from None
                continue
            ultimoBloco = time.monotonic()
            self.insistencia.conferir()
            if bloco is None:
                break

            # Só com som chegando e ela calada: medir durante uma resposta longa
            # não pega áudio nenhum. Se mesmo assim falhar, tenta de novo depois.
            if self.remedir and not falando and not self.pausado:
                self.remedir = False
                if not self.medirASala(teto=self.limiar):
                    self.remedir = True
                ultimoBloco = time.monotonic()
                continue

            temVoz = float(np.sqrt(np.mean(bloco**2))) > self.limiar

            if not falando:
                self.antes.append(bloco)
                if temVoz:
                    # A fala já começou antes de passarmos do limiar; o que
                    # ficou guardado é justamente a primeira sílaba.
                    falando = list(self.antes)
                    self.antes.clear()
                    quieto = 0
                    comVoz = 1
                    vozSeguida = 1
                continue

            falando.append(bloco)
            if temVoz:
                comVoz += 1
                vozSeguida += 1
                # Só uma sequência conta como "ainda falando". Ver
                # `VOZ_PARA_CONTINUAR`: um bloco solto zerando o silêncio é o
                # que fazia a frase nunca fechar.
                if vozSeguida >= VOZ_PARA_CONTINUAR:
                    quieto = 0
            else:
                vozSeguida = 0
                quieto += 1

            noTeto = len(falando) >= self.maximo
            if quieto >= self.silencio or noTeto:
                trecho, falando = falando, []
                self.antes.clear()
                segundos = len(trecho) * BLOCO / TAXA
                if noTeto:
                    logger.warning(
                        "frase cortada no teto de %.0fs (só %.1fs com voz) — "
                        "o limiar de %.4f pode estar alto para esta sala",
                        segundos,
                        comVoz * BLOCO / TAXA,
                        self.limiar,
                    )
                if comVoz >= self.minimo:
                    self.avisarQueFechou()
                    logger.info("frase de %.1fs (%.1fs com voz)", segundos, comVoz * BLOCO / TAXA)
                    yield np.concatenate(trecho)
                else:
                    logger.debug("so %d blocos com voz; era ruido, nao pergunta", comVoz)
                comVoz = 0
                vozSeguida = 0
