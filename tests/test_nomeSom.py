"""O nome conferido pelo som: confirma, veta, acorda sozinho e nunca atrapalha o Vosk."""

from __future__ import annotations

import logging
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from roboteye.config import HearingSettings
from roboteye.hearing import nomeSom, voskEars
from roboteye.hearing.factory import createEars
from roboteye.hearing.nome import NomeNoParcial
from roboteye.hearing.nomeSom import (
    CONFIRMA,
    RESTO_S,
    SOZINHA,
    NomeConferido,
    SomDoNome,
    criarDetector,
)
from roboteye.hearing.voskEars import VoskEars
from test_nome import PERGUNTA, VoskFalso, conversar

BLOCO = bytes(960)  # 30 ms
SIM, NAO, TALVEZ = SOZINHA + 1, CONFIRMA - 1, (SOZINHA + CONFIRMA) / 2


class SomFalso:
    """Uma nota por bloco, de um roteiro; uma exceção no roteiro é levantada."""

    def __init__(self, notas: list) -> None:
        self.roteiro = list(notas)

    def notas(self, bloco: bytes) -> list[float]:
        nota = self.roteiro.pop(0) if self.roteiro else NAO
        if isinstance(nota, Exception):
            raise nota
        return [nota]


@pytest.fixture(autouse=True)
def parcialACadaBloco(monkeypatch) -> None:
    monkeypatch.setattr(voskEars, "PARCIAL_A_CADA", 1)
    # Os roteiros são de poucos blocos: caberiam inteiros no tempo que se ignora.
    monkeypatch.setattr(nomeSom, "RESTO_S", 0.0)


def montar(notas: list | None) -> tuple[VoskEars, list[str]]:
    """O ouvido com o detector ligado (ou desligado, sem notas) e o que ele avisa."""
    criar = None
    if notas is not None:

        def criar(o):
            return NomeConferido(NomeNoParcial(lambda: o.parcial, "atlas"), SomFalso(notas))

    ouvido = VoskEars(Path("modelo"), palavra="atlas", criarDetector=criar)
    ordem: list[str] = []
    ouvido.aoOuvirONome(lambda: ordem.append("nome"))
    ouvido.aoSumirONome(lambda: ordem.append("sumiu"))
    return ouvido, ordem


def escutar(ouvido: VoskEars, ordem: list[str], roteiro: list[tuple[str, str]]) -> list[str]:
    for _ in roteiro:
        ouvido.blocos.put_nowait(BLOCO)
    ouvido.blocos.put_nowait(None)
    for frase in ouvido.reconhecer(VoskFalso(roteiro)):
        ordem.append(frase.texto)
    return ordem


def ouvir(roteiro, notas) -> list[str]:
    return escutar(*montar(notas), roteiro)


class TestDesligado:
    def testDeFabricaEstaDesligado(self, monkeypatch) -> None:
        assert HearingSettings().nomeDetector is False
        monkeypatch.delenv("ROBOTEYE_HEARING_NOME_DETECTOR", raising=False)
        assert HearingSettings.fromEnv().nomeDetector is False
        monkeypatch.setenv("ROBOTEYE_HEARING_NOME_DETECTOR", "true")
        assert HearingSettings.fromEnv().nomeDetector is True

    def testAFabricaEntregaOMesmoDetectorDeHoje(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
        ouvido = createEars(HearingSettings(enabled=True, modelPath=tmp_path))
        assert type(ouvido.detector) is NomeNoParcial

    def testNemImportaOnnxNemODetector(self) -> None:
        codigo = (
            "import sys, types; sys.modules['sounddevice'] = types.ModuleType('sounddevice')\n"
            "from roboteye.config import HearingSettings\n"
            "from roboteye.hearing.factory import createEars\n"
            "createEars(HearingSettings(enabled=True))\n"
            "assert not {'onnxruntime', 'roboteye.hearing.nomeSom'} & set(sys.modules)"
        )
        subprocess.run([sys.executable, "-c", codigo], check=True, timeout=60)

    def testOutroNomeFicaSoComOVosk(self, monkeypatch, tmp_path) -> None:
        """A rede só aprendeu "Atlas": com outro nome ela vetaria todos."""
        monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
        ouvido = createEars(
            HearingSettings(enabled=True, modelPath=tmp_path, wakeWord="iris", nomeDetector=True)
        )
        assert type(ouvido.detector) is NomeNoParcial


class TestJuntos:
    def testConfirmaEReageUmaVez(self) -> None:
        assert ouvir(PERGUNTA, [NAO, TALVEZ]) == ouvir(PERGUNTA, None)

    def testConfirmaMesmoSeOSomConcordouAntes(self) -> None:
        assert ouvir(PERGUNTA, [TALVEZ, NAO, NAO])[0] == "nome"

    def testConfirmacaoQueChegaDepoisNaoSePerde(self) -> None:
        roteiro = [("parcial", "atlas")] * 10 + [("fim", "atlas oi")]
        ouvido, ordem = montar([NAO] * 5 + [TALVEZ])
        assert escutar(ouvido, ordem, roteiro) == ["nome", "atlas oi"]

    def testConfirmacaoTardeDemaisNaoVale(self) -> None:
        roteiro = [("parcial", "atlas")] * 30 + [("fim", "atlas oi")]
        assert ouvir(roteiro, [NAO] * 20 + [TALVEZ] * 5) == ["atlas oi"]

    def testVetaAReacaoMasAFraseSegueComoHoje(self) -> None:
        assert ouvir(PERGUNTA, [NAO] * 5) == ["atlas que horas são"]
        ouvindo, perguntas, *_ = conversar(["atlas que horas são"])
        assert perguntas == ["que horas são"], "o veto é só da face"
        assert ouvindo[-1] is False

    def testAcordaSozinho(self) -> None:
        roteiro = [("parcial", ""), ("parcial", "a cruz"), ("parcial", "a cruz"), ("fim", "")]
        assert ouvir(roteiro, [NAO, SIM, SIM]) == ["nome", "sumiu"]

    def testSozinhoAvisaDeNovoQuandoOVoskEscreve(self) -> None:
        """O segundo aviso é o que arma o "Oi?"; a face não vira duas vezes."""
        ouvido, _ = montar([SIM])
        so: list[bool] = []
        ouvido.aoOuvirONome(lambda: so.append(ouvido.soPeloSom))
        escutar(ouvido, [], [("parcial", ""), *PERGUNTA])
        assert so == [True, False]

    @pytest.mark.parametrize("notas", [None, [NAO, TALVEZ], [NAO, SIM]])
    def testComOVoskJuntoOAvisoEUmSo(self, notas) -> None:
        ouvido, _ = montar(notas)
        so: list[bool] = []
        ouvido.aoOuvirONome(lambda: so.append(ouvido.soPeloSom))
        escutar(ouvido, [], PERGUNTA)
        assert so == [False]

    def testNotaMediaSemOVoskNaoAcorda(self) -> None:
        assert ouvir([("parcial", "um")] * 3 + [("fim", "um")], [TALVEZ] * 3) == ["um"]

    def testCadaFraseValeDeNovo(self) -> None:
        assert ouvir(PERGUNTA * 2, [TALVEZ] * 10).count("nome") == 2

    def testONomeQuePassouNaoViraAFaceDeNovo(self, monkeypatch) -> None:
        """Só "Atlas" fecha a frase em 0,5 s, com a nota dele ainda alta."""
        monkeypatch.setattr(nomeSom, "RESTO_S", RESTO_S)
        roteiro = [("parcial", "")] * 12 + [("parcial", "atlas"), ("fim", "atlas")]
        roteiro += [("parcial", "")] * 20
        assert ouvir(roteiro, [NAO] * 12 + [SIM] * 9) == ["nome", "atlas"]

    def testNotaVelhaNaoConfirmaNomeNovo(self, monkeypatch) -> None:
        """Visto pelo Validador: um "atlas" falso do Vosk 0,95 s depois da fala."""
        monkeypatch.setattr(nomeSom, "RESTO_S", RESTO_S)
        roteiro = [("parcial", "")] * 12 + [("parcial", "atlas")] * 17 + [("fim", "atlas")]
        roteiro += [("parcial", "")] * 14 + [("parcial", "atlas")] * 3 + [("fim", "atlântico")]
        notas = [NAO] * 12 + [SIM] * 20  # alta até 0,6 s depois do nome
        assert ouvir(roteiro, notas) == ["nome", "atlas", "atlântico"]


class TestOi:
    """Sozinho o som só vira a face; quem arma o "Oi?" é o nome escrito pelo Vosk."""

    def chamar(self, *soPeloSom: bool):
        ouvindo, _, _, app = conversar([])
        for so in soPeloSom:
            app.ears.soPeloSom = so
            app.aoOuvirONome()
        armado = app.chamado is not None
        app.cancelarPergunta()
        return ouvindo, armado

    def testSozinhoViraAFaceSemArmar(self) -> None:
        assert self.chamar(True) == ([True], False)

    def testOVoskEscreveuDepoisArmaSemVirarDeNovo(self) -> None:
        assert self.chamar(True, False) == ([True], True)

    def testComOVoskArmaNaHora(self) -> None:
        assert self.chamar(False) == ([True], True)


class TestFalha:
    @pytest.mark.parametrize("quando", [0, 1, 2])
    def testErroNoMeioSegueSoComOVosk(self, quando, caplog) -> None:
        """Antes, durante e depois de o Vosk escrever o nome: a reação não se perde."""
        with caplog.at_level(logging.WARNING):
            ordem = ouvir(PERGUNTA * 2, [NAO] * quando + [RuntimeError("onnx caiu")])
        assert ordem == ["nome", "atlas que horas são"] * 2
        assert [r.getMessage() for r in caplog.records if "detector do nome" in r.getMessage()] == [
            "detector do nome falhou; sigo so com o vosk: onnx caiu"
        ]

    def testErroDepoisDeReagirNaoReageDeNovo(self) -> None:
        assert ouvir(PERGUNTA, [NAO, SIM, RuntimeError("x")]) == ["nome", "atlas que horas são"]

    def testSemOModeloFicaOVosk(self, tmp_path, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            detector = criarDetector(lambda: "oi atlas", "atlas", tmp_path)
        assert type(detector) is NomeNoParcial and detector.ouvir(BLOCO)
        assert len(caplog.records) == 1

    def testSemOnnxruntimeFicaOVosk(self, monkeypatch, tmp_path, caplog) -> None:
        monkeypatch.setitem(sys.modules, "onnxruntime", None)
        with caplog.at_level(logging.WARNING):
            detector = criarDetector(lambda: "", "atlas", tmp_path)
        assert type(detector) is NomeNoParcial
        assert len(caplog.records) == 1

    def testAFabricaComOModeloFaltandoAindaOuve(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
        ouvido = createEars(HearingSettings(enabled=True, modelPath=tmp_path, nomeDetector=True))
        ouvido.parcial = "oi atlas"
        assert ouvido.detector.ouvir(BLOCO)


class TestEnquantoElaFala:
    def testNomeNoMeioDaFalaDelaNaoReage(self) -> None:
        ouvido, ordem = montar([SIM])
        ouvido.pausar()  # pausou com um bloco ainda na fila
        assert escutar(ouvido, ordem, [("parcial", "eu sou a atlas")]) == []

    def testDepoisDoPararElaAtendeDeNovo(self) -> None:
        """Parar devolve o microfone: o nome da frase seguinte precisa valer."""
        ouvido, ordem = montar([SIM, NAO, NAO, SIM])
        ouvido.pausar()
        escutar(ouvido, ordem, [("parcial", "eu sou a atlas"), ("fim", "")])
        ouvido.retomar()
        ouvido.descartarPendentes()  # o silêncio de partida, que não está no roteiro
        assert escutar(ouvido, ordem, PERGUNTA) == ["nome", "atlas que horas são"]


class TestSom:
    """As contas em volta dos modelos, com modelos de mentira no lugar dos dois."""

    @pytest.fixture
    def som(self, monkeypatch, tmp_path) -> SomDoNome:
        class Sessao:
            def __init__(self, caminho, *_, **__) -> None:
                self.mel = caminho.endswith(nomeSom.MEL)

            def run(self, _, entrada):
                x = next(iter(entrada.values()))
                if self.mel:
                    assert x.shape == (1, 1760)
                    return [np.zeros((8, 1, 1, 32), np.float32)]
                assert x.shape == (1, 76, 32, 1)
                return [np.zeros((1, 1, 1, 96), np.float32)]

        falso = types.SimpleNamespace(SessionOptions=types.SimpleNamespace, InferenceSession=Sessao)
        monkeypatch.setitem(sys.modules, "onnxruntime", falso)
        return SomDoNome(tmp_path)

    def testUmaNotaACada80MsDepoisDeEncher(self, som) -> None:
        porBloco = [len(som.notas(BLOCO)) for _ in range(400)]  # 12 s
        # 10 passos enchem os quadros, mais 13 a janela da rede
        assert sum(porBloco) == 400 * 480 // 1280 - 9 - 13
        assert max(porBloco) == 1

    def testNaoGuardaSomSemFim(self, som) -> None:
        for _ in range(400):
            som.notas(BLOCO)
        assert len(som.som) < 1760 and len(som.quadros) == 76

    def testOsPesosVaoNoPacoteESaoOsRegistrados(self) -> None:
        import hashlib

        doc = (Path(__file__).parents[1] / "TREINO-E-OTIMIZACAO.md").read_text(encoding="utf-8")
        assert hashlib.sha256(nomeSom.PESOS.read_bytes()).hexdigest() in doc
