"""Confere o nome pelo som, junto com o que o Vosk entendeu.

O Vosk escreve "atlas" para "atlântico", "aplausos" e "a tela às vezes", e perde o
nome quando a sala faz barulho. Uma rede pequena, que só sabe dizer "isto soou
como Atlas", corrige os dois lados: sem ela concordar o Vosk não vira a face, e com
muita certeza ela vira sozinha.

**Vale só para a reação.** A frase fechada continua decidida pelo texto do Vosk
(`gatilho.py`): aqui ninguém responde nem deixa de responder.

Desligado de fábrica (`ROBOTEYE_HEARING_NOME_DETECTOR`). Origem e licença dos
modelos, e as medidas, em TREINO-E-OTIMIZACAO.md.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from pathlib import Path

import numpy as np

from roboteye.hearing.nome import DetectorDoNome, NomeNoParcial
from roboteye.loggingSetup import getLogger

logger = getLogger(__name__)

#: Os extratores, baixados por `scripts/baixar-modelo-escuta.sh --nome`.
MEL = "melspectrogram.onnx"
TRACOS = "embedding_model.onnx"
#: A rede do nome, treinada neste projeto.
PESOS = Path(__file__).with_name("nome-atlas.npz")

#: Uma nota a cada 80 ms, e o som anterior que o primeiro quadro dela precisa.
PASSO = 1280
CONTEXTO = 480
#: Quantos quadros de 10 ms cada traço vê, e quantos traços a rede olha.
QUADROS = 76
JANELA = 14

#: Acima disto ela acorda sem o Vosk; abaixo de `CONFIRMA`, o Vosk não vale.
SOZINHA = 5.0
CONFIRMA = -3.0
#: Quanto antes e depois do Vosk a nota ainda fala do mesmo nome, em segundos.
ANTES_S = 1.0
DEPOIS_S = 0.5
#: Depois que a frase fecha, a nota do nome que acabou de passar ainda sai alta. Um
#: "Atlas" novo leva mais que isto para ser dito.
RESTO_S = 0.3


class SomDoNome:
    """A nota de "acabei de ouvir Atlas", a cada 80 ms de som."""

    def __init__(self, pasta: Path) -> None:
        import onnxruntime

        opcoes = onnxruntime.SessionOptions()
        # Um núcleo só: os outros são do Vosk, da voz e do modelo de linguagem.
        opcoes.intra_op_num_threads = 1
        opcoes.inter_op_num_threads = 1

        def abrir(nome: str):
            return onnxruntime.InferenceSession(
                str(pasta / nome), opcoes, providers=["CPUExecutionProvider"]
            )

        self.mel = abrir(MEL)
        self.tracos = abrir(TRACOS)
        with np.load(PESOS) as pesos:
            self.pesos = {nome: pesos[nome].astype(np.float32) for nome in pesos.files}
        self.som: np.ndarray = np.zeros(CONTEXTO, dtype=np.float32)
        self.quadros: np.ndarray = np.zeros((0, 32), dtype=np.float32)
        self.janela: deque[np.ndarray] = deque(maxlen=JANELA)

    def notas(self, bloco: bytes) -> list[float]:
        """Junta o bloco ao que já ouviu e devolve as notas que ficaram prontas."""
        novo: np.ndarray = np.frombuffer(bloco, dtype=np.int16).astype(np.float32)
        self.som = np.concatenate([self.som, novo])
        prontas = []
        while len(self.som) >= CONTEXTO + PASSO:
            trecho, self.som = self.som[: CONTEXTO + PASSO], self.som[PASSO:]
            nota = self.passo(trecho)
            if nota is not None:
                prontas.append(nota)
        return prontas

    def passo(self, trecho: np.ndarray) -> float | None:
        quadros = self.mel.run(None, {"input": trecho[None]})[0].reshape(-1, 32)
        self.quadros = np.concatenate([self.quadros, quadros[-8:] / 10 + 2])[-QUADROS:]
        if len(self.quadros) < QUADROS:
            return None
        entrada = self.quadros[None, :, :, None]
        self.janela.append(self.tracos.run(None, {"input_1": entrada})[0].reshape(96))
        if len(self.janela) < JANELA:
            return None
        p = self.pesos
        x = ((np.stack(self.janela) - p["m"]) / p["s"]).ravel()
        x = np.maximum(p["w0"] @ x + p["w1"], 0)
        x = np.maximum(p["w2"] @ x + p["w3"], 0)
        return float((p["w4"] @ x + p["w5"])[0])


class NomeConferido:
    """O nome no parcial do Vosk, conferido pelo som.

    Se o som falhar no meio do caminho, fica só o Vosk, como se nunca tivesse
    sido ligado: o robô não pode ficar surdo por causa de um enfeite.
    """

    def __init__(self, noParcial: NomeNoParcial, som: SomDoNome) -> None:
        self.noParcial = noParcial
        self.som: SomDoNome | None = som
        self.agora = 0.0
        self.notas: deque[tuple[float, float]] = deque()
        #: Até quando as notas ainda são da frase que fechou.
        self.restoAte = 0.0
        #: Quando o Vosk escreveu o nome nesta frase; None se ainda não escreveu.
        self.escrito: float | None = None
        self.ouvi = False
        #: O som ouviu e o Vosk ainda não escreveu. Pode ser engano: a face vira, mas
        #: ninguém diz "Oi?" (`Application.aoOuvirONome`).
        self.soPeloSom = False

    def ouvir(self, bloco: bytes) -> bool:
        """Verdadeiro quando ouve o nome; e outra vez se foi só o som e o Vosk o escrever."""
        escreveu = self.noParcial.ouvir(bloco)
        self.agora += len(bloco) / 32000  # int16 a 16 kHz
        if escreveu:
            self.escrito = self.agora
        certeza = self.medir(bloco)
        if self.soPeloSom:
            self.soPeloSom = not escreveu
            return escreveu
        if self.ouvi or not self.noParcial.alvo:
            return False
        self.ouvi = certeza or self.confirmado()
        self.soPeloSom = self.ouvi and self.escrito is None
        return self.ouvi

    def medir(self, bloco: bytes) -> bool:
        """Guarda as notas do bloco e diz se alguma basta sem o Vosk."""
        if self.som is None:
            return False
        try:
            novas = self.som.notas(bloco)
        except Exception as exc:
            logger.warning("detector do nome falhou; sigo so com o vosk: %s", exc)
            self.som = None
            return False
        if self.agora < self.restoAte:
            return False
        self.notas.extend((self.agora, nota) for nota in novas)
        while self.notas and self.notas[0][0] < self.agora - ANTES_S - DEPOIS_S:
            self.notas.popleft()
        return any(nota > SOZINHA for nota in novas)

    def confirmado(self) -> bool:
        if self.escrito is None:
            return False
        if self.som is None:
            return True  # sem o som, vale o que o Vosk escreveu
        if self.agora > self.escrito + DEPOIS_S:
            return False
        return any(nota > CONFIRMA for t, nota in self.notas if t >= self.escrito - ANTES_S)

    def recomecar(self) -> None:
        self.noParcial.recomecar()
        self.notas.clear()
        self.restoAte = self.agora + RESTO_S
        self.escrito = None
        self.ouvi = False
        self.soPeloSom = False


def criarDetector(lerParcial: Callable[[], str], palavra: str, pasta: Path) -> DetectorDoNome:
    """O detector com o som, ou só o Vosk quando falta o modelo ou o onnxruntime."""
    noParcial = NomeNoParcial(lerParcial, palavra)
    try:
        return NomeConferido(noParcial, SomDoNome(pasta))
    except Exception as exc:
        logger.warning("detector do nome indisponivel; sigo so com o vosk: %s", exc)
        return noParcial
