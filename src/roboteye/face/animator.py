"""A vida dos olhos.

Este modulo nao importa pygame: e logica pura sobre o tempo decorrido, o que o
torna testavel e independente da taxa de quadros. Cada passo produz um
`EyeFrame` — duas `EyeShape` — que o renderizador transforma em pixels.

Como a face ganha vida, em camadas, da mais lenta para a mais rapida:

1. **Forma de repouso**  — a expressao atual, alcancada por interpolacao. Nunca
   ha troca seca de desenho: bravo vira feliz atravessando os estados do meio.
2. **Respiracao**        — oscilacao lentissima de altura. Quase invisivel, mas
   e o que separa "parado" de "vivo".
3. **Olhar**             — sacadas: saltos rapidos entre pontos de fixacao, com
   pausas longas. Olho de verdade nao desliza, ele salta e espera.
4. **Microssacadas**     — tremores minusculos durante a fixacao. O olho humano
   nunca fica realmente imovel.
5. **Piscada**           — assimetrica: fecha rapido, abre devagar.
6. **Atividade**         — pensar e falar sobrepoem seus proprios movimentos.

O olho direito persegue o esquerdo com um atraso de alguns quadros. E um exagero
minusculo, mas e o que impede a face de parecer duas formas identicas coladas.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

from roboteye.face import easing
from roboteye.face.easing import Tween
from roboteye.face.expressions import IDLE_WEIGHTS, REST_WEIGHT, Expression
from roboteye.face.layout import LOOK_RANGE
from roboteye.face.shapes import (
    HIDDEN_MOUTH,
    Color,
    EyeShape,
    MouthShape,
    accentFor,
    mouthFor,
    presetFor,
)

#: Paleta base, quando o ambiente nao diz outra.
DEFAULT_EYE_COLOR: Color = (4, 201, 253)
DEFAULT_BACKGROUND: Color = (0, 0, 0)

# --- transicao de expressao --------------------------------------------------
MORPH_DURATION = 0.38
MORPH_DURATION_FAST = 0.18

# --- piscada -----------------------------------------------------------------
#: A 60 FPS, fechar em 0,085 s dava so cinco quadros e a piscada saia seca.
#: Estes valores ficam na faixa de uma piscada humana e rendem o dobro de
#: quadros, o que se traduz em movimento visivelmente mais macio.
BLINK_CLOSE_DURATION = 0.11
BLINK_OPEN_DURATION = 0.19
#: Tempo com o olho fechado no fundo da piscada.
BLINK_HOLD = 0.045

#: Onde ficam as palpebras no fundo da piscada.
#:
#: A piscada antiga encolhia a *altura* do olho, o que o comprimia na direcao do
#: proprio centro: o olho sumia por igual de cima e de baixo, como se fosse
#: espremido. Ninguem pisca assim. Aqui quem se move e a palpebra de cima, que
#: desce sobre um olho de altura constante — e a de baixo sobe um pouco ao seu
#: encontro, como a palpebra inferior de verdade faz.
#:
#: A soma deixa de proposito uma fresta: no fundo da piscada sobra um traco
#: fino, entao a face nunca apaga por completo.
CLOSED_TOP_LID = 0.82
CLOSED_BOTTOM_LID = 0.16

#: Cobertura somada no fundo da piscada. E ela, e nao cada palpebra em separado,
#: que define o quanto o olho fecha — o que permite repartir a cobertura de
#: outro jeito quando a expressao ja levantou a palpebra de baixo, sem que a
#: fresta final mude de espessura. Veja `close_lids`.
CLOSED_COVERAGE = CLOSED_TOP_LID + CLOSED_BOTTOM_LID

#: O olho incha de leve enquanto a palpebra o comprime. E o velho
#: "esmaga e estica" da animacao classica: sem isso a palpebra parece atravessar
#: o olho em vez de pressiona-lo.
BLINK_BULGE = 0.035

#: Quanto o olhar cai durante a piscada, em unidades base. Piscar de verdade
#: leva o olho junto.
BLINK_DIP = 7.0

BLINK_INTERVAL = (2.8, 7.0)
BLINK_INTERVAL_THINKING = (1.4, 3.0)
#: Chance de a piscada vir dobrada, como acontece de verdade.
DOUBLE_BLINK_CHANCE = 0.18

# --- olhar -------------------------------------------------------------------
SACCADE_DURATION = (0.07, 0.11)
GAZE_HOLD = (1.3, 3.6)
GAZE_HOLD_THINKING = (0.5, 1.1)
#: Quanto o olho direito atrasa em relacao ao esquerdo.
FOLLOW_RATE = 34.0

# --- microssacadas -----------------------------------------------------------
MICRO_INTERVAL = (0.35, 1.3)
MICRO_AMPLITUDE = 9.0
MICRO_DURATION = 0.05

# --- respiracao --------------------------------------------------------------
BREATH_FREQUENCY = 0.19
BREATH_HEIGHT = 0.014
BREATH_DRIFT = 4.0

# --- curiosidade (o olho externo cresce ao olhar para o lado) ----------------
CURIOUS_GAIN = 0.16
CURIOUS_LOSS = 0.06

# --- humor ocioso ------------------------------------------------------------
IDLE_EXPRESSION_INTERVAL = (9.0, 18.0)

# --- falar -------------------------------------------------------------------
#: Frequencias incomensuraveis, na faixa silabica da fala (~2 a 6 Hz): a soma
#: nunca se repete, entao o pulso soa organico em vez de metronomico.
#:
#: Isto e o plano B. Quando ha audio de verdade para medir, o envelope vem dele
#: e o olho se move junto com a voz; estas senoides so entram quando o caminho
#: de audio nao informa amplitude nenhuma — um motor silencioso, por exemplo.
SPEECH_FREQUENCIES = ((2.7, 0.50, 0.0), (4.3, 0.30, 1.3), (6.1, 0.20, 2.7))

#: Com que rapidez o olho segue a voz. Subir depressa e descer devagar e o que
#: da peso ao movimento: o ataque de uma silaba e abrupto, a queda nao.
SPEECH_ATTACK = 26.0
SPEECH_RELEASE = 9.0

#: O envelope medido vive em 0..1; o sintetico, em -1..1. Esta curva leva um ao
#: outro e, de quebra, levanta os trechos baixos: fala normal fica na parte de
#: baixo da escala, e sem isso o olho quase nao se mexeria.
SPEECH_CURVE = 0.6
#: Amplitudes pequenas de proposito. O olho deve parecer respirar junto com a
#: voz, nao tremer. Desde que a boca passou a abrir com a voz, quem fala e ela:
#: com o olho pulsando a 5,5% os dois disputavam a silaba e a face inteira
#: parecia bater no ritmo, em vez de so a boca falar e o olhar acompanhar.
SPEECH_HEIGHT = 0.025
SPEECH_WIDTH = 0.012
SPEECH_LIFT = 3.0
SPEECH_ONSET_POP = 1.075
#: Subida e volta do salto. Sem a subida o olho crescia 20 px num quadro so.
SPEECH_ONSET_RISE = 0.12
SPEECH_ONSET_DURATION = 0.3
#: Com que rapidez o pulso da voz entra no olho e sai dele nas pontas da fala.
SPEECH_BLEND_RATE = 14.0

# --- pensar ------------------------------------------------------------------
THINKING_LOOK_UP = -78.0
THINKING_SPREAD = 0.55
#: Antecipacao: antes de olhar para cima, o olhar da uma caida rapida.
THINKING_ANTICIPATION = 26.0
THINKING_ANTICIPATION_DURATION = 0.13

# --- sacudidas ---------------------------------------------------------------
LAUGH_FREQUENCY = 3.4
LAUGH_AMPLITUDE = 34.0
LAUGH_DURATION = 2.0
DIZZY_FREQUENCY = 2.1
DIZZY_AMPLITUDE = 26.0
DIZZY_DURATION = 2.6

#: Com que rapidez uma sacudida entra e sai.
SHAKE_BLEND_RATE = 14.0

# --- furia (o tremor de quem esta "maluco de brabo") -------------------------
#: Vibracao rapida e curta dos olhos no modo RAGE. Rapida o bastante para ler
#: como um rosnado contido, pequena o bastante para nao virar a cara inteira.
RAGE_SHAKE_FREQUENCY = 13.0
RAGE_SHAKE_AMPLITUDE = 5.0

# --- vortice do tonto --------------------------------------------------------
#: Velocidade de giro da espiral, em radianos por segundo.
SWIRL_SPEED = 7.0
#: Tempos de entrada e saida do vortice (ele nasce e some suave, nao seco).
SWIRL_RAMP_IN = 0.4
SWIRL_RAMP_OUT = 0.6
#: Com que rapidez o valor do vortice persegue o alvo.
SWIRL_RATE = 9.0

# --- boca --------------------------------------------------------------------
#: Quanto a voz abre a boca no pico, somado a abertura de repouso da fala.
MOUTH_SPEECH_GAIN = 0.4
#: Boca aberta fica mais estreita: "a" e "o" juntam os cantos. Sem isso a boca
#: so crescia para baixo e lia como um grafico de volume, nao como fala.
MOUTH_SPEECH_NARROW = 0.14
#: A boca segue a voz por uma mola amortecida, nao direto pelo volume. O volume
#: muda a cada 20 ms; seguido direto, a boca tremia sem nunca fechar nem abrir
#: de verdade. Uns 4 Hz de resposta e a cadencia das silabas: abre na vogal,
#: fecha na consoante, e o leve repique da mola (amortecimento abaixo de 1) e o
#: que da peso de queixo ao movimento.
MOUTH_SPRING_FREQUENCY = 26.0
MOUTH_SPRING_DAMPING = 0.62
#: Passo maximo da integracao da mola: um quadro atrasado nao a faz explodir.
MOUTH_SPRING_STEP = 0.01
#: Portao de contraste sobre o volume (ja curvado por `SPEECH_CURVE`): abaixo
#: do piso a boca fecha, acima do teto abre toda. Sem ele a fala inteira ficava
#: no meio da escala e a boca so ondulava.
MOUTH_GATE = (0.22, 0.82)
#: Entre silabas de uma mesma frase a boca nao volta a ser um risco: fica uma
#: fresta. So fecha de todo numa pausa de verdade, quando a frase esfria.
MOUTH_PHRASE_FLOOR = 0.12
MOUTH_PHRASE_RISE = 12.0
MOUTH_PHRASE_FALL = 2.5
#: Vogais: cada silaba sorteia uma, de -1 ("i", "e": larga e baixa) a +1 ("o",
#: "u": estreita e redonda). Nao e reconhecimento de fonema, e variacao: com a
#: mesma forma em toda silaba a boca parecia um medidor de volume.
MOUTH_VOWELS = (-1.0, -0.5, 0.0, 0.0, 0.3, 0.7, 1.0)
MOUTH_VOWEL_RATE = 16.0
MOUTH_VOWEL_ROUND = 0.26
MOUTH_VOWEL_WIDE = 0.1
#: Silaba nova: a mola passou deste ponto subindo, depois de ter descido do outro.
MOUTH_SYLLABLE = (0.5, 0.25)
#: Quanto cada humor abre a boca ao falar: alegre fala aberto, cansada mal
#: mexe a boca, brava fala entre dentes.
MOUTH_MOOD_GAIN: dict[Expression, float] = {
    Expression.HAPPY: 1.15,
    Expression.LAUGH: 1.2,
    Expression.TIRED: 0.6,
    Expression.ANGRY: 0.7,
    Expression.RAGE: 0.55,
    Expression.DIZZY: 0.8,
}
#: Quanto do olhar a boca acompanha. A boca vive mais perto do "rosto" que os
#: olhos, entao anda menos que eles quando ela olha para o lado — e essa
#: diferenca e a paralaxe de uma cabeca virando. Com 6% (o valor antigo) a boca
#: ficava parada enquanto os olhos iam ate a borda, e a face se desmontava.
MOUTH_GAZE_FOLLOW = 0.35
#: Quanto das sacudidas (riso, tontura, furia) chega a boca. Menos que 1 pelo
#: mesmo motivo da paralaxe: a cabeca balanca, a boca vai junto, um pouco menos.
MOUTH_SHAKE_FOLLOW = 0.7

# --- ouvir -------------------------------------------------------------------
#: Inclinacao de cabeca enquanto ouve, em unidades base: um olho um pouco mais
#: alto que o outro. E o gesto de cachorro atento, e e o que separa "ouvindo"
#: de "neutro com olho grande" a distancia.
LISTEN_TILT = 14.0
#: Quanto o olho cresce com a voz de quem fala. Pequeno: e um aceno, nao um eco.
LISTEN_PULSE = 0.045
#: O microfone nao tem escala fixa — cada placa e cada sala dao um nivel. O
#: nivel e normalizado entre um piso (o ruido da sala) e um pico (a voz mais
#: alta recente). O piso sobe devagar e desce rapido; o pico, o contrario.
LISTEN_FLOOR_RISE = 0.3
LISTEN_FLOOR_FALL = 6.0
LISTEN_PEAK_DECAY = 0.4
#: Pico minimo (RMS): uma sala quieta nao pode ser amplificada ate parecer voz.
LISTEN_MIN_PEAK = 0.02
LISTEN_ATTACK = 20.0
LISTEN_RELEASE = 6.0

# --- deriva da face (a presenca viva) ----------------------------------------
#: Uma deriva lenta aplicada aos olhos E a boca juntos, para a face inteira
#: respirar como um corpo em vez de pecas soltas. Frequencias incomensuraveis,
#: entao o movimento nunca se repete. Pequena e de graca: e so posicao.
FACE_DRIFT_X = 7.0
FACE_DRIFT_Y = 4.0
FACE_DRIFT_FREQUENCY_X = 0.08
FACE_DRIFT_FREQUENCY_Y = 0.053

# --- dormir ------------------------------------------------------------------
SLEEP_DURATION = 0.55
WAKE_BLINKS = 2


@dataclass(frozen=True, slots=True)
class EyeFrame:
    """O par de olhos num instante, pronto para desenhar.

    Alem das formas, o quadro carrega a paleta e a boca ja resolvidas: a logica
    temporal (incluindo a transicao de cor e de boca) vive aqui no animador, e o
    renderizador so recebe numeros prontos. Os campos novos tem padrao, entao
    quem monta um quadro a mao (a folha de contato, os testes) continua podendo
    passar so os olhos.
    """

    expression: Expression
    left: EyeShape
    right: EyeShape
    eyeColor: Color = DEFAULT_EYE_COLOR
    backgroundColor: Color = DEFAULT_BACKGROUND
    mouth: MouthShape = HIDDEN_MOUTH
    #: Quanto o olho virou vortice, de 0 (olho normal) a 1 (so a espiral).
    swirl: float = 0.0
    #: Rotacao da espiral, em radianos.
    swirlPhase: float = 0.0


def lerpColor(a: Color, b: Color, t: float) -> Color:
    """Interpola duas cores componente a componente."""
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    inverse = 1.0 - t
    return (
        round(a[0] * inverse + b[0] * t),
        round(a[1] * inverse + b[1] * t),
        round(a[2] * inverse + b[2] * t),
    )


def closeLids(shape: EyeShape, blink: float) -> EyeShape:
    """Leva as palpebras de onde estao ate a posicao de olho fechado.

    Interpolar ate o alvo, em vez de somar a cobertura, e o que faz a piscada
    funcionar a partir de qualquer expressao: um olho ja semicerrado de raiva
    fecha o resto do caminho, em vez de estourar o limite.

    O alvo, porem, nao pode ser fixo. Com um alvo fixo, piscar a partir de um
    sorriso *baixava* a palpebra inferior — de 0,44 para 0,16 — e o sorriso se
    desmanchava no meio da piscada para se refazer depois. Era o que fazia a
    piscada parecer errada em toda expressao que usa a palpebra de baixo.

    Aqui a palpebra inferior e um piso: ela nunca recua, e a de cima cobre o que
    faltar. Como a soma das duas e sempre a mesma, o traco que sobra no fundo da
    piscada tem a mesma espessura venha ela de onde vier.

    A inclinacao afrouxa junto, pelo mesmo motivo: um olho fechado nao tem canto
    caido. Mantida ate o fim, ela fechava a raiva em diagonal, como um corte.
    """
    bottomTarget = max(CLOSED_BOTTOM_LID, shape.bottomLid)
    topTarget = CLOSED_COVERAGE - bottomTarget

    closed = shape.withLids(
        top=shape.topLid + (topTarget - shape.topLid) * blink,
        bottom=shape.bottomLid + (bottomTarget - shape.bottomLid) * blink,
    )
    return replace(closed, topLidSlant=shape.topLidSlant * (1.0 - blink))


class EyeAnimator:
    """Produz o movimento dos olhos, quadro a quadro."""

    def __init__(
        self,
        *,
        idleAnimations: bool = True,
        rng: random.Random | None = None,
        baseEyeColor: Color = DEFAULT_EYE_COLOR,
        baseBackground: Color = DEFAULT_BACKGROUND,
    ) -> None:
        self.rng = rng or random.Random()
        self.idleAnimations = idleAnimations
        self.baseEye = baseEyeColor
        self.baseBackground = baseBackground

        # -- o que ela sente e o que ela faz --------------------------------
        self.mood = Expression.NEUTRAL
        #: O humor que a conversa deixou: a cara que o sorteio ocioso mais escolhe.
        self.restMood = Expression.NEUTRAL
        self.activityAtual: Expression | None = None
        self.sleeping = False
        #: Quanto da vida (deriva, respiracao, olhar) chega ao rosto: 1 acordada,
        #: 0 dormindo. Cortada de uma vez, a boca saltava ate 57 px ao dormir.
        self.presenca = Tween(1.0, easing.easeInOutCubic)

        # -- transicao de forma ---------------------------------------------
        self.leftFrom = presetFor(Expression.NEUTRAL)
        self.rightFrom = self.leftFrom
        self.leftTo = self.leftFrom
        self.rightTo = self.leftFrom
        self.morph = Tween(1.0, easing.easeInOutCubic)

        # -- transicao de boca e de cor (acompanham o mesmo morph) ----------
        self.mouthFrom = mouthFor(Expression.NEUTRAL)
        self.mouthTo = self.mouthFrom
        self.eyeFrom = baseEyeColor
        self.eyeTo = baseEyeColor
        self.bgFrom = baseBackground
        self.bgTo = baseBackground

        # -- vortice do tonto ------------------------------------------------
        self.swirl = 0.0
        self.swirlPhase = 0.0

        # -- olhar -----------------------------------------------------------
        self.gazeX = Tween(0.0, easing.easeOutCubic)
        self.gazeY = Tween(0.0, easing.easeOutCubic)
        self.microX = Tween(0.0, easing.easeOutQuad)
        self.microY = Tween(0.0, easing.easeOutQuad)
        self.followX = 0.0
        self.followY = 0.0

        # -- piscada ----------------------------------------------------------
        self.blink = Tween(0.0, easing.easeInQuad)
        self.blinkPhase = "open"
        self.holdLeft = 0.0
        self.queuedBlinks = 0

        # -- fala -------------------------------------------------------------
        self.speechPop = Tween(1.0, easing.easeOutBack)
        #: Ultima amplitude medida do audio, ou None se ninguem esta medindo.
        self.speechLevel: float | None = None
        #: A mesma amplitude depois de suavizada, que e a que move o olho.
        self.speechSmoothed = 0.0
        #: O ultimo pulso da voz, e quanto dele vale: some aos poucos no fim.
        self.speechEnvelope = 0.0
        self.speechWeight = 0.0
        #: Mola da boca (abertura de 0 a ~1 e velocidade), o "calor" da frase e a
        #: vogal corrente; ver `mouthSpeech`.
        self.mouthOpen = 0.0
        self.mouthVelocity = 0.0
        self.mouthPhrase = 0.0
        self.vowel = 0.0
        self.vowelTarget = 0.0
        self.syllableArmed = True

        # -- escuta -----------------------------------------------------------
        #: RMS cru do microfone, ou None se a escuta nao informa nivel.
        self.hearingRms: float | None = None
        self.hearingFloor = 0.0
        self.hearingPeak = LISTEN_MIN_PEAK
        self.hearingSmoothed = 0.0

        # -- o que a boca herda do movimento dos olhos --------------------------
        #: Sacudida media dos dois olhos neste quadro, para a boca ir junto.
        self.shakeX = 0.0
        self.shakeY = 0.0
        #: A ultima sacudida de cada olho, e quanto dela vale agora.
        self.shake = (0.0, 0.0, 0.0, 0.0)
        self.shakeWeight = 0.0

        # -- relogios ----------------------------------------------------------
        self.clock = 0.0
        self.moodClock = 0.0
        self.activityClock = 0.0
        self.nextBlink = self.sample(BLINK_INTERVAL)
        self.blinkClock = 0.0
        self.nextGaze = self.sample(GAZE_HOLD)
        self.gazeClock = 0.0
        self.nextMicro = self.sample(MICRO_INTERVAL)
        self.microClock = 0.0
        self.nextMood = self.sample(IDLE_EXPRESSION_INTERVAL)
        self.idleClock = 0.0

    # -----------------------------------------------------------------------
    # Comandos
    # -----------------------------------------------------------------------
    def setMood(self, expression: Expression) -> None:
        """Define o humor de repouso. Expressoes de atividade sao ignoradas."""
        if not expression.isMood or expression == self.mood:
            return
        self.mood = expression
        self.moodClock = 0.0
        self.retarget(MORPH_DURATION)

    def setActivity(self, activity: Expression | None) -> None:
        """Marca que ela esta pensando, falando, ou nenhum dos dois."""
        if activity is not None and not activity.isActivity:
            raise ValueError(f"{activity} nao e uma atividade valida")
        if activity == self.activityAtual:
            return

        previous = self.activityAtual
        self.activityAtual = activity
        self.activityClock = 0.0

        if activity is not None:
            self.sleeping = False

        if activity is Expression.THINKING:
            self.beginThinking()
        elif activity is Expression.SPEAKING:
            self.beginSpeaking()
        elif activity is Expression.LISTENING:
            self.beginListening()
        elif previous is not None:
            # Voltou ao repouso: o olhar desce de volta ao centro.
            self.lookAt(0.0, 0.0, duration=0.22)

        self.retarget(MORPH_DURATION_FAST if activity else MORPH_DURATION)

    def setSpeechLevel(self, level: float | None) -> None:
        """Informa a amplitude do audio que esta tocando, de 0 a 1.

        `None` significa "ninguem esta medindo" — nao "silencio". A diferenca
        importa: em silencio o olho deve ficar parado, mas sem medicao ele deve
        cair no movimento sintetico, senao a face fica imovel enquanto fala num
        motor que nao produz PCM.
        """
        self.speechLevel = None if level is None else min(1.0, max(0.0, level))

    def setHearingLevel(self, rms: float | None) -> None:
        """Informa o RMS cru do microfone; `None` se a escuta nao mede nada.

        So move a face enquanto ela esta ouvindo: e o sinal, para quem fala, de
        que a voz esta chegando. Fora disso o valor e so acompanhado, para o
        piso de ruido ja estar calibrado quando a escuta abrir.
        """
        self.hearingRms = None if rms is None else max(0.0, rms)

    def blinkNow(self) -> None:
        """Forca uma piscada imediata.

        Dormindo, nao ha o que piscar: os olhos ja estao fechados, e a palpebra
        descer sobre um olho fechado nao le como piscar, le como defeito.
        """
        if self.sleeping:
            return
        if self.blinkPhase == "open":
            self.startBlink()

    def sleep(self) -> None:
        if self.sleeping:
            return
        self.sleeping = True
        self.activityAtual = None
        # Uma piscada dobrada sorteada um instante antes de dormir ficaria na
        # fila e dispararia com ela ja dormindo. A fila morre aqui.
        self.queuedBlinks = 0
        self.lookAt(0.0, 0.0, duration=0.4)
        self.retarget(SLEEP_DURATION)

    def wake(self) -> None:
        if not self.sleeping:
            return
        self.sleeping = False
        # A primeira piscada vem assim que os olhos abrem; antes, so a fila era
        # armada, e ela esperava a proxima piscada sorteada, segundos depois.
        self.blinkClock = 0.0
        self.nextBlink = MORPH_DURATION
        self.queuedBlinks = WAKE_BLINKS - 1
        self.retarget(MORPH_DURATION)

    def toggleSleep(self) -> None:
        self.wake() if self.sleeping else self.sleep()

    @property
    def isSleeping(self) -> bool:
        return self.sleeping

    @property
    def activity(self) -> Expression | None:
        """A atividade imposta agora (pensar, falar, ouvir), ou None."""
        return self.activityAtual

    @property
    def currentExpression(self) -> Expression:
        if self.sleeping:
            return Expression.SLEEP
        # Falando, a cara é a do humor (a voz continua pulsando olho e boca,
        # que olham `activityAtual`); brava continua brava pensando e ouvindo.
        if self.activityAtual is Expression.SPEAKING and self.mood is not Expression.NEUTRAL:
            return self.mood
        if self.activityAtual is not None and self.mood in (Expression.ANGRY, Expression.RAGE):
            return self.mood
        return self.activityAtual or self.mood

    # -----------------------------------------------------------------------
    # Passo de animacao
    # -----------------------------------------------------------------------
    def update(self, dt: float) -> EyeFrame:
        """Avanca a animacao em `dt` segundos e devolve o quadro resultante."""
        dt = max(0.0, min(dt, 0.1))  # uma travada longa nao teleporta a face
        self.clock += dt
        self.moodClock += dt
        self.activityClock += dt

        self.updateMood(dt)
        self.updateGaze(dt)
        self.updateBlink(dt)

        presenca = 0.0 if self.sleeping else 1.0
        if self.presenca.target != presenca:
            self.presenca.to(presenca, SLEEP_DURATION)
        self.presenca.update(dt)

        self.morph.update(dt)
        self.speechPop.update(dt)
        if self.speechPop.done and self.speechPop.target != 1.0:
            self.speechPop.to(1.0, SPEECH_ONSET_DURATION, easing.easeOutBack)

        # A amplitude da voz e medida uma vez por quadro: o olho e a boca pulsam
        # com ela juntos. Medir duas vezes adiantaria o suavizador em dobro.
        falando = self.activityAtual is Expression.SPEAKING
        if falando:
            self.speechEnvelope = self.speechDrive(dt)
        self.speechWeight = easing.approach(
            self.speechWeight, 1.0 if falando else 0.0, dt, SPEECH_BLEND_RATE
        )
        envelope = self.speechEnvelope * self.speechWeight
        hearing = self.hearingDrive(dt)

        left = self.leftFrom.lerp(self.leftTo, self.morph.value)
        right = self.rightFrom.lerp(self.rightTo, self.morph.value)
        left, right = self.applyLife(left, right, dt, envelope, hearing)

        mouth = self.mouthFrom.lerp(self.mouthTo, self.morph.value)
        self.mouthSpeech(dt)
        mouth = self.animateMouth(mouth)

        eyeColor = lerpColor(self.eyeFrom, self.eyeTo, self.morph.value)
        bgColor = lerpColor(self.bgFrom, self.bgTo, self.morph.value)

        swirl = self.updateSwirl(dt)

        return EyeFrame(
            expression=self.currentExpression,
            left=left,
            right=right,
            eyeColor=eyeColor,
            backgroundColor=bgColor,
            mouth=mouth,
            swirl=swirl,
            swirlPhase=self.swirlPhase,
        )

    # -----------------------------------------------------------------------
    # Camadas de movimento
    # -----------------------------------------------------------------------
    def applyLife(
        self,
        left: EyeShape,
        right: EyeShape,
        dt: float,
        speechEnvelope: float,
        hearing: float = 0.0,
    ) -> tuple[EyeShape, EyeShape]:
        """Sobrepoe a forma de repouso tudo aquilo que se mexe."""
        blink = self.blink.value
        breath = math.sin(2.0 * math.pi * BREATH_FREQUENCY * self.clock)

        height = 1.0
        width = 1.0
        lift = breath * BREATH_DRIFT

        height *= 1.0 + breath * BREATH_HEIGHT * self.presenca.value

        # -- piscar: a palpebra desce, o olho nao encolhe --------------------
        if blink > 0.001:
            left = closeLids(left, blink)
            right = closeLids(right, blink)
            width *= 1.0 + blink * BLINK_BULGE
            lift += blink * BLINK_DIP

        # -- falar: o olho pulsa junto com a voz ------------------------------
        height *= 1.0 + speechEnvelope * SPEECH_HEIGHT
        width *= 1.0 - speechEnvelope * SPEECH_WIDTH
        lift -= speechEnvelope * SPEECH_LIFT

        # -- ouvir: o olho cresce um tico com a voz de quem fala --------------
        if hearing > 0.0:
            height *= 1.0 + hearing * LISTEN_PULSE
            width *= 1.0 + hearing * LISTEN_PULSE * 0.5

        pop = self.speechPop.value
        height *= pop
        width *= pop

        left = left.scaled(width=width, height=height)
        right = right.scaled(width=width, height=height)

        # -- olhar, com o direito atrasado em relacao ao esquerdo ------------
        gazeX = self.gazeX.value + self.microX.value
        gazeY = self.gazeY.value + self.microY.value
        self.followX = easing.approach(self.followX, gazeX, dt, FOLLOW_RATE)
        self.followY = easing.approach(self.followY, gazeY, dt, FOLLOW_RATE)

        # A deriva lenta move os dois olhos (e a boca) juntos: a face respira como
        # um corpo, nao como pecas soltas.
        driftX, driftY = self.faceDrift()
        left = left.moved(gazeX + driftX, gazeY + lift + driftY)
        right = right.moved(self.followX + driftX, self.followY + lift + driftY)

        # -- curiosidade: o olho do lado para onde ela olha cresce -----------
        left, right = self.applyCuriosity(left, right, gazeX)

        # -- sacudidas passageiras -------------------------------------------
        left, right = self.applyShake(left, right, dt)

        return left, right

    def applyCuriosity(
        self, left: EyeShape, right: EyeShape, gazeX: float
    ) -> tuple[EyeShape, EyeShape]:
        """O olho mais proximo da borda para onde ela olha fica maior.

        Truque emprestado do RoboEyes: sugere interesse, e quebra a simetria que
        faria os dois olhos parecerem um so objeto duplicado.
        """
        amount = min(1.0, abs(gazeX) / LOOK_RANGE)
        if amount < 0.05:
            return left, right

        grow = 1.0 + CURIOUS_GAIN * amount
        shrink = 1.0 - CURIOUS_LOSS * amount

        if gazeX < 0:
            return left.scaled(height=grow), right.scaled(height=shrink)
        return left.scaled(height=shrink), right.scaled(height=grow)

    def applyShake(self, left: EyeShape, right: EyeShape, dt: float) -> tuple[EyeShape, EyeShape]:
        """Aplica as sacudidas e guarda a media delas, que a boca herda."""
        sacudida = self.shakeOffsets()
        ativa = any(sacudida)
        if ativa:
            self.shake = sacudida
        # Cortada no meio, a sacudida some de onde parou em vez de voltar num salto.
        self.shakeWeight = easing.approach(
            self.shakeWeight, 1.0 if ativa else 0.0, dt, SHAKE_BLEND_RATE
        )
        leftX, leftY, rightX, rightY = (valor * self.shakeWeight for valor in self.shake)
        self.shakeX = (leftX + rightX) * 0.5
        self.shakeY = (leftY + rightY) * 0.5
        return left.moved(leftX, leftY), right.moved(rightX, rightY)

    def shakeOffsets(self) -> tuple[float, float, float, float]:
        """Deslocamento passageiro de cada olho: (esq. x, esq. y, dir. x, dir. y).

        Riso sacode na vertical; tontura, na horizontal e fora de fase; furia
        treme sem descanso.
        """
        if self.sleeping:
            return 0.0, 0.0, 0.0, 0.0

        # Falando, so a risada sacode: e ela que esta rindo, e o riso tem de
        # aparecer no corpo junto com o som. As outras ficam para o repouso.
        if self.activityAtual is not None and self.mood is not Expression.LAUGH:
            return 0.0, 0.0, 0.0, 0.0

        if self.mood is Expression.RAGE:
            # Os olhos vao em sentidos opostos no eixo x, o que da o ar de quem
            # ferve por dentro em vez de so sacudido.
            phase = 2.0 * math.pi * RAGE_SHAKE_FREQUENCY * self.clock
            jitterX = math.sin(phase) * RAGE_SHAKE_AMPLITUDE
            jitterY = math.sin(phase * 1.3 + 1.0) * RAGE_SHAKE_AMPLITUDE * 0.6
            return jitterX, jitterY, -jitterX, jitterY

        if self.mood is Expression.LAUGH and self.moodClock < LAUGH_DURATION:
            decay = 1.0 - self.moodClock / LAUGH_DURATION
            offset = math.sin(2.0 * math.pi * LAUGH_FREQUENCY * self.moodClock)
            offset *= LAUGH_AMPLITUDE * decay
            return 0.0, offset, 0.0, offset

        if self.mood is Expression.DIZZY and self.moodClock < DIZZY_DURATION:
            decay = 1.0 - self.moodClock / DIZZY_DURATION
            phase = 2.0 * math.pi * DIZZY_FREQUENCY * self.moodClock
            amplitude = DIZZY_AMPLITUDE * decay
            return math.sin(phase) * amplitude, 0.0, math.sin(phase + 2.4) * amplitude, 0.0

        return 0.0, 0.0, 0.0, 0.0

    def animateMouth(self, mouth: MouthShape) -> MouthShape:
        """Da vida a boca: ela anda como parte do rosto e fala com a voz.

        A boca soma as mesmas camadas de posicao dos olhos — deriva, respiracao,
        olhar e sacudidas —, com a mesma fase e amplitude. Antes ela tinha a
        propria respiracao (mais forte que a dos olhos), quase nao seguia o
        olhar e ficava parada no riso enquanto os olhos pulavam: as pecas se
        moviam cada uma no seu compasso, e era isso que fazia a face parecer
        montada em vez de inteira.

        O que fica de fora de proposito e o que e do olho: a queda da piscada e
        o "pulo" da fala. Boca que desce quando o olho pisca parece puxada por
        um fio.
        """
        breath = math.sin(2.0 * math.pi * BREATH_FREQUENCY * self.clock)
        driftX, driftY = self.faceDrift()
        gazeX = (self.gazeX.value + self.microX.value + self.followX) * 0.5
        gazeY = (self.gazeY.value + self.microY.value + self.followY) * 0.5

        offsetX = driftX + gazeX * MOUTH_GAZE_FOLLOW + self.shakeX * MOUTH_SHAKE_FOLLOW
        offsetY = (
            driftY
            + breath * BREATH_DRIFT
            + gazeY * MOUTH_GAZE_FOLLOW
            + self.shakeY * MOUTH_SHAKE_FOLLOW
        )
        # Dormindo ela fica parada no centro, e vai ate la junto com os olhos.
        offsetX *= self.presenca.value
        offsetY *= self.presenca.value
        # Fora da fala a mola ja descansa em zero; nao precisa de um "se".
        drive = self.mouthOpen * MOUTH_MOOD_GAIN.get(self.currentExpression, 1.0)
        rounded = max(0.0, self.vowel)
        wide = max(0.0, -self.vowel)
        # "i" abre pouco e estica; "o" abre mais e junta os cantos.
        openness = mouth.openness + drive * MOUTH_SPEECH_GAIN * (1.0 - 0.4 * wide + 0.15 * rounded)
        openness = min(1.0, max(0.0, openness))
        width = mouth.width * (
            1.0
            - drive * (MOUTH_SPEECH_NARROW + MOUTH_VOWEL_ROUND * rounded)
            + drive * MOUTH_VOWEL_WIDE * wide
        )

        return replace(
            mouth,
            width=width,
            openness=openness,
            offsetX=mouth.offsetX + offsetX,
            offsetY=mouth.offsetY + offsetY,
        )

    def mouthSpeech(self, dt: float) -> None:
        """Avanca a mola da boca rumo ao volume da voz (ou a zero, calada)."""
        if self.activityAtual is Expression.SPEAKING:
            if self.speechLevel is None:
                level = (self.syntheticEnvelope(self.activityClock) + 1.0) * 0.5
            else:
                level = self.speechLevel**SPEECH_CURVE
            low, high = MOUTH_GATE
            gated = easing.clamp((level - low) / (high - low))
            gated = gated * gated * (3.0 - 2.0 * gated)
        else:
            gated = 0.0

        rate = MOUTH_PHRASE_RISE if gated > self.mouthPhrase else MOUTH_PHRASE_FALL
        self.mouthPhrase = easing.approach(self.mouthPhrase, gated, dt, rate)
        target = max(gated, MOUTH_PHRASE_FLOOR * min(1.0, self.mouthPhrase * 3.0))

        # Mola semi-implicita em passos curtos: estavel mesmo num quadro longo.
        omega = MOUTH_SPRING_FREQUENCY
        steps = max(1, math.ceil(dt / MOUTH_SPRING_STEP))
        h = dt / steps
        for _ in range(steps):
            accel = omega * omega * (target - self.mouthOpen)
            accel -= 2.0 * MOUTH_SPRING_DAMPING * omega * self.mouthVelocity
            self.mouthVelocity += accel * h
            self.mouthOpen += self.mouthVelocity * h
        if self.mouthOpen < 0.0:
            self.mouthOpen, self.mouthVelocity = 0.0, 0.0

        rise, fall = MOUTH_SYLLABLE
        if self.syllableArmed and self.mouthOpen > rise:
            self.syllableArmed = False
            self.vowelTarget = self.rng.choice(MOUTH_VOWELS)
        elif self.mouthOpen < fall:
            self.syllableArmed = True
        self.vowel = easing.approach(self.vowel, self.vowelTarget, dt, MOUTH_VOWEL_RATE)

    def hearingDrive(self, dt: float) -> float:
        """Quanto a voz de quem fala esta chegando, de 0 a 1, suavizado.

        So vale enquanto ela ouve; fora disso o piso e o pico continuam sendo
        acompanhados, mas o valor devolvido cai a zero.
        """
        rms = self.hearingRms
        if rms is None:
            self.hearingSmoothed = easing.approach(self.hearingSmoothed, 0.0, dt, LISTEN_RELEASE)
            return self.hearingSmoothed

        floorRate = LISTEN_FLOOR_RISE if rms > self.hearingFloor else LISTEN_FLOOR_FALL
        self.hearingFloor = easing.approach(self.hearingFloor, rms, dt, floorRate)
        self.hearingPeak = max(
            LISTEN_MIN_PEAK, rms, self.hearingPeak * (1.0 - LISTEN_PEAK_DECAY * dt)
        )

        target = 0.0
        if self.activityAtual is Expression.LISTENING:
            span = max(self.hearingPeak - self.hearingFloor, 1e-6)
            target = min(1.0, max(0.0, (rms - self.hearingFloor) / span))

        rate = LISTEN_ATTACK if target > self.hearingSmoothed else LISTEN_RELEASE
        self.hearingSmoothed = easing.approach(self.hearingSmoothed, target, dt, rate)
        return self.hearingSmoothed

    def faceDrift(self) -> tuple[float, float]:
        """Deriva lenta comum a olhos e boca: a face se move como um corpo so."""
        t = self.clock
        presenca = self.presenca.value
        return (
            math.sin(2.0 * math.pi * FACE_DRIFT_FREQUENCY_X * t) * FACE_DRIFT_X * presenca,
            math.sin(2.0 * math.pi * FACE_DRIFT_FREQUENCY_Y * t + 1.3) * FACE_DRIFT_Y * presenca,
        )

    def updateSwirl(self, dt: float) -> float:
        """O vortice do tonto: sobe quando ela fica tonta, gira, e some ao passar.

        So existe durante o humor DIZZY e some junto com ele. Uma atividade
        (pensar, falar) tem prioridade e zera o alvo, como todo o resto.
        """
        target = 0.0
        if (
            self.mood is Expression.DIZZY
            and self.activityAtual is None
            and not self.sleeping
            and self.moodClock < DIZZY_DURATION
        ):
            rampIn = self.moodClock / SWIRL_RAMP_IN
            rampOut = (DIZZY_DURATION - self.moodClock) / SWIRL_RAMP_OUT
            target = max(0.0, min(1.0, rampIn, rampOut))

        self.swirl = easing.approach(self.swirl, target, dt, SWIRL_RATE)
        if self.swirl > 0.001:
            self.swirlPhase = (self.swirlPhase + dt * SWIRL_SPEED) % (2.0 * math.pi)
        return self.swirl

    def resolveColors(self, expression: Expression) -> tuple[Color, Color]:
        """Paleta de uma expressao: o acento quando ha, a base quando nao."""
        accent = accentFor(expression)
        return (
            accent.eye if accent.eye is not None else self.baseEye,
            accent.background if accent.background is not None else self.baseBackground,
        )

    def speechDrive(self, dt: float) -> float:
        """O que move o olho enquanto ela fala, de -1 a 1.

        Prefere a amplitude medida do audio; so cai nas senoides quando nao ha
        medicao nenhuma. Nos dois casos o valor passa por um suavizador com
        subida rapida e descida lenta, que e o que impede o olho de tremer a
        cada quadro e o que da peso ao movimento.
        """
        measured = self.speechLevel
        if measured is None:
            return self.syntheticEnvelope(self.activityClock)

        target = measured**SPEECH_CURVE
        rate = SPEECH_ATTACK if target > self.speechSmoothed else SPEECH_RELEASE
        self.speechSmoothed = easing.approach(self.speechSmoothed, target, dt, rate)

        # De 0..1 para -1..1: em silencio o olho descansa um pouco abaixo do
        # repouso, e nos picos sobe acima dele.
        return self.speechSmoothed * 2.0 - 1.0

    def syntheticEnvelope(self, t: float) -> float:
        """Curva de -1 a 1 que imita o ritmo irregular da fala."""
        return sum(
            amplitude * math.sin(2.0 * math.pi * frequency * t + phase)
            for frequency, amplitude, phase in SPEECH_FREQUENCIES
        )

    # -----------------------------------------------------------------------
    # Agendas
    # -----------------------------------------------------------------------
    def updateMood(self, dt: float) -> None:
        """Encerra humores passageiros e sorteia novos quando ela esta ociosa."""
        if self.mood.isTransient:
            limit = LAUGH_DURATION if self.mood is Expression.LAUGH else DIZZY_DURATION
            if self.moodClock >= limit:
                seguinte = Expression.HAPPY if self.mood is Expression.LAUGH else Expression.NEUTRAL
                self.setMood(seguinte)

        if not self.idleAnimations or self.activityAtual is not None or self.sleeping:
            return

        self.idleClock += dt
        if self.idleClock >= self.nextMood:
            self.idleClock = 0.0
            self.nextMood = self.sample(IDLE_EXPRESSION_INTERVAL)
            self.setMood(self.weightedMood())

    def updateGaze(self, dt: float) -> None:
        self.gazeX.update(dt)
        self.gazeY.update(dt)
        self.microX.update(dt)
        self.microY.update(dt)

        if self.sleeping:
            return

        # Sacada: salta para um novo ponto de fixacao e espera la.
        self.gazeClock += dt
        hold = self.nextGaze
        if self.gazeClock >= hold:
            self.gazeClock = 0.0
            self.nextGaze = self.sample(
                GAZE_HOLD_THINKING if self.activityAtual is Expression.THINKING else GAZE_HOLD
            )
            targetX, targetY = self.nextFixation()
            self.lookAt(targetX, targetY)

        # Microssacada: o olho nunca fica de fato imovel.
        self.microClock += dt
        if self.microClock >= self.nextMicro:
            self.microClock = 0.0
            self.nextMicro = self.sample(MICRO_INTERVAL)
            self.microX.to(self.rng.uniform(-1, 1) * MICRO_AMPLITUDE, MICRO_DURATION)
            self.microY.to(self.rng.uniform(-1, 1) * MICRO_AMPLITUDE * 0.6, MICRO_DURATION)

    def updateBlink(self, dt: float) -> None:
        self.blink.update(dt)

        if self.blinkPhase == "closing" and self.blink.done:
            # Uma pausa curta com o olho fechado, antes de reabrir. Sem ela a
            # palpebra inverte o sentido no mesmo quadro, e o olho percebe isso
            # como um repique.
            self.blinkPhase = "held"
            self.holdLeft = BLINK_HOLD
            return

        if self.blinkPhase == "held":
            self.holdLeft -= dt
            if self.holdLeft <= 0.0:
                self.blinkPhase = "opening"
                # A palpebra parte do repouso, entao a curva precisa arrancar do
                # zero: com uma curva de saida ela sairia na velocidade maxima
                # logo apos a pausa, e isso se ve como um repuxao.
                self.blink.to(0.0, BLINK_OPEN_DURATION, easing.easeInOutCubic)
            return

        if self.blinkPhase == "opening" and self.blink.done:
            self.blinkPhase = "open"
            self.blinkClock = 0.0
            if self.queuedBlinks > 0 and not self.sleeping:
                self.queuedBlinks -= 1
                self.startBlink()
            return

        if self.blinkPhase != "open" or self.sleeping:
            return

        self.blinkClock += dt
        if self.blinkClock >= self.nextBlink:
            self.startBlink()
            if self.rng.random() < DOUBLE_BLINK_CHANCE:
                self.queuedBlinks = 1

    # -----------------------------------------------------------------------
    # Acoes internas
    # -----------------------------------------------------------------------
    def startBlink(self) -> None:
        self.blinkPhase = "closing"
        self.blinkClock = 0.0
        self.nextBlink = self.sample(
            BLINK_INTERVAL_THINKING if self.activityAtual is Expression.THINKING else BLINK_INTERVAL
        )
        self.blink.to(1.0, BLINK_CLOSE_DURATION, easing.easeInQuad)

    def lookAt(self, x: float, y: float, duration: float | None = None) -> None:
        """Move o olhar com o perfil de uma sacada: arranque forte, freada longa."""
        span = duration if duration is not None else self.sample(SACCADE_DURATION)
        self.gazeX.to(x, span, easing.easeOutCubic)
        self.gazeY.to(y, span, easing.easeOutCubic)

    def nextFixation(self) -> tuple[float, float]:
        """Escolhe o proximo ponto para onde olhar."""
        if self.activityAtual is Expression.THINKING:
            # Pensando, o olhar vagueia pela parte de cima do campo de visao.
            side = self.rng.choice((-1.0, 1.0)) * self.rng.uniform(0.3, 1.0)
            return LOOK_RANGE * THINKING_SPREAD * side, THINKING_LOOK_UP

        if self.activityAtual is Expression.LISTENING:
            # Ouvindo, ela nao tira o olho de quem fala; so a microssacada segue.
            return 0.0, 0.0

        if self.activityAtual is Expression.SPEAKING:
            # Falando, ela encara quem ouve, com desvios curtos.
            return LOOK_RANGE * self.rng.uniform(-0.22, 0.22), self.rng.uniform(-12.0, 12.0)

        options = (-1.0, -0.5, 0.0, 0.0, 0.5, 1.0)
        return LOOK_RANGE * self.rng.choice(options), self.rng.uniform(-20.0, 20.0)

    def beginThinking(self) -> None:
        """Antecipacao: o olhar cai um instante antes de subir para pensar."""
        self.lookAt(self.gazeX.value, THINKING_ANTICIPATION, THINKING_ANTICIPATION_DURATION)
        self.gazeClock = 0.0
        self.nextGaze = THINKING_ANTICIPATION_DURATION

    def beginListening(self) -> None:
        """Olha para frente e para de vaguear: o robo esta prestando atencao."""
        self.lookAt(0.0, 0.0, 0.16)
        self.gazeClock = 0.0

    def beginSpeaking(self) -> None:
        """Um pequeno salto de escala no instante em que a voz comeca."""
        self.speechPop.to(SPEECH_ONSET_POP, SPEECH_ONSET_RISE, easing.easeOutQuad)
        self.lookAt(0.0, 0.0, 0.18)
        self.gazeClock = 0.0

    def retarget(self, duration: float) -> None:
        """Comeca a interpolar da forma atual ate a forma da expressao corrente."""
        progress = self.morph.value
        self.leftFrom = self.leftFrom.lerp(self.leftTo, progress)
        self.rightFrom = self.rightFrom.lerp(self.rightTo, progress)
        # A boca e a cor atravessam o mesmo morph dos olhos: tudo chega junto, sem
        # a boca mudar antes ou a cor depois.
        self.mouthFrom = self.mouthFrom.lerp(self.mouthTo, progress)
        self.eyeFrom = lerpColor(self.eyeFrom, self.eyeTo, progress)
        self.bgFrom = lerpColor(self.bgFrom, self.bgTo, progress)

        self.leftTo, self.rightTo = self.targetShapes()
        self.mouthTo = mouthFor(self.currentExpression)
        self.eyeTo, self.bgTo = self.resolveColors(self.currentExpression)

        self.morph.snap(0.0)
        self.morph.to(1.0, duration, easing.easeInOutCubic)

    def targetShapes(self) -> tuple[EyeShape, EyeShape]:
        """Forma de repouso de cada olho na expressao atual.

        A assimetria entre os dois olhos e deliberada: e ela que transforma uma
        forma geometrica em algo com intencao.
        """
        expression = self.currentExpression
        base = presetFor(expression)

        if expression is Expression.THINKING:
            # Um olho mais fechado que o outro: a cara de quem esta matutando.
            # A diferenca e pequena de proposito — exagerar vira caricatura.
            return replace(base, topLid=0.09), replace(base, topLid=0.21)

        if expression is Expression.DIZZY:
            return replace(base, topLid=0.28), replace(base, topLid=0.14, topLidSlant=0.2)

        if expression is Expression.LISTENING:
            # Cabeca inclinada: um olho sobe, o outro desce. Vai pela forma de
            # repouso, entao entra e sai com o mesmo morph da expressao.
            return base.moved(dy=LISTEN_TILT), base.moved(dy=-LISTEN_TILT)

        if expression is Expression.RAGE:
            # Um olho mais cerrado que o outro: a cara de quem perdeu a linha.
            return replace(base, topLid=0.40), replace(base, topLid=0.50)

        return base, base

    # -----------------------------------------------------------------------
    # Sorteios
    # -----------------------------------------------------------------------
    def sample(self, interval: tuple[float, float]) -> float:
        return self.rng.uniform(*interval)

    def weightedMood(self) -> Expression:
        weights = dict(IDLE_WEIGHTS)
        weights[self.restMood] = weights.get(self.restMood, 0) + REST_WEIGHT
        candidates = [
            expression
            for expression, weight in weights.items()
            if expression != self.mood
            for _ in range(weight)
        ]
        return self.rng.choice(candidates) if candidates else Expression.NEUTRAL
