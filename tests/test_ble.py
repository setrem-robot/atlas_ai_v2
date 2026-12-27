"""Testes da ponte Bluetooth.

Nao precisam de radio: o que se testa aqui e o tratamento das linhas que chegam
pelo BLE, que e logica pura — a mesma que o firmware do ESP32 fazia em C++.
"""

from __future__ import annotations

import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from roboteye.ble import NUS_RX, NUS_SERVICE, NUS_TX, EntregaMqtt, PonteBLE, anunciarPeloKernel
from roboteye.ble.mqtt import rotulo
from roboteye.ble.nus import MAX_LINHA
from roboteye.cli import main


@pytest.fixture
def recebidos() -> list[dict]:
    return []


@pytest.fixture
def ponte(recebidos: list[dict]) -> PonteBLE:
    return PonteBLE(recebidos.append)


def escrever(ponte: PonteBLE, dados: bytes) -> None:
    """Simula um pacote BLE chegando na caracteristica de escrita."""
    ponte.aoReceber(list(dados))


class TestProtocolo:
    def testOsUuidsSaoOsDoNordicUartService(self) -> None:
        # Os mesmos do firmware do ESP32 e do RobotBleIds no app. Mudar aqui
        # sem mudar la faz o app parar de achar o robo.
        assert NUS_SERVICE == "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
        assert NUS_RX == "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
        assert NUS_TX == "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


class TestLinhasQueChegam:
    def testComandoSimples(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        escrever(ponte, b'{"cmd":"F"}\n')
        assert recebidos == [{"cmd": "F"}]

    def testDuasMensagensNoMesmoPacote(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        # Um pacote BLE pode trazer mais de uma linha colada.
        escrever(ponte, b'{"cmd":"F"}\n{"cmd":"S"}\n')
        assert recebidos == [{"cmd": "F"}, {"cmd": "S"}]

    def testMensagemPartidaEmDoisPacotes(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        # E uma linha pode chegar pela metade.
        escrever(ponte, b'{"cmd":')
        assert recebidos == []
        escrever(ponte, b'"F"}\n')
        assert recebidos == [{"cmd": "F"}]

    def testLinhaSemQuebraAindaNaoEComando(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        escrever(ponte, b'{"cmd":"F"}')
        assert recebidos == []

    def testLinhaEmBrancoEIgnorada(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        escrever(ponte, b"\n\n")
        assert recebidos == []


class TestLixoNaLinha:
    def testJsonInvalidoNaoDerrubaAPonte(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        escrever(ponte, b"nao sou json\n")
        assert recebidos == []
        # E a proxima mensagem boa continua funcionando.
        escrever(ponte, b'{"cmd":"F"}\n')
        assert recebidos == [{"cmd": "F"}]

    def testJsonQueNaoEObjetoERecusado(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        # `[1,2,3]` e JSON valido e nao e um comando.
        escrever(ponte, b"[1,2,3]\n")
        assert recebidos == []

    def testLinhaLongaDemaisEDescartada(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        # Sem teto, um fluxo sem quebra de linha encheria a memoria. O teto vem
        # da constante, e nao de um numero escrito aqui: repetir o valor faria
        # este teste continuar verde depois de o limite mudar de um lado so.
        escrever(ponte, b"x" * (MAX_LINHA + 1))
        assert recebidos == []
        escrever(ponte, b'{"cmd":"F"}\n')
        assert recebidos == [{"cmd": "F"}]

    def testOTetoDaLinhaEOMesmoDoEsp32(self) -> None:
        """`MAX_LINE` no `esp32_ble_bridge.ino` e o fatiamento da rota no app.

        As duas pontes (ESP32 e Pi) precisam aceitar exatamente as mesmas
        mensagens: com limites diferentes, uma mensagem entre um teto e o outro
        funciona por um caminho e some pelo outro, sem erro em lugar nenhum.
        """
        assert MAX_LINHA == 512


class TestQuandoOCelularSome:
    def testDesconectarMandaParar(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        # O app manda "F" quando o dedo desce e "S" quando sobe. Se a conexao
        # morre entre os dois, o "S" nunca chega — e o robo fica andando.
        escrever(ponte, b'{"cmd":"F"}\n')
        ponte.aoDesconectar()
        assert recebidos[-1] == {"tipo": "parada_emergencia"}

    def testSobraDeLinhaNaoAtravessaConexoes(self, ponte: PonteBLE, recebidos: list[dict]) -> None:
        # Meia mensagem de uma conexao nao pode se juntar com a metade de
        # outra e virar um comando que ninguem mandou.
        escrever(ponte, b'{"cmd":')
        ponte.aoDesconectar()
        ponte.aoConectar()
        escrever(ponte, b'"F"}\n')
        assert {"cmd": "F"} not in recebidos


CELULAR_A = {"device": "/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA"}
CELULAR_B = {"device": "/org/bluez/hci0/dev_BB_BB_BB_BB_BB_BB"}


class TestDoisCelulares:
    """O BlueZ aceita mais de um celular, e cada um manda as suas linhas."""

    def testMeiaLinhaDeUmNaoEstragaAParadaDoOutro(self, ponte, recebidos) -> None:
        ponte.aoReceber(b'{"tipo":"mot', CELULAR_B)
        ponte.aoReceber(b'{"tipo":"parada_emergencia"}\n', CELULAR_A)
        ponte.aoReceber(b'or"}\n', CELULAR_B)
        assert recebidos == [{"tipo": "parada_emergencia"}, {"tipo": "motor"}]

    def testUmConectarNaoApagaALinhaDoOutro(self, ponte, recebidos) -> None:
        ponte.aoReceber(b'{"cmd":', CELULAR_A)
        ponte.aoConectar(SimpleNamespace(address="BB:BB:BB:BB:BB:BB"))
        ponte.aoReceber(b'"S"}\n', CELULAR_A)
        assert recebidos == [{"cmd": "S"}]

    def testDesconectarDescartaSoASobraDele(self, ponte, recebidos) -> None:
        ponte.aoReceber(b'{"cmd":', CELULAR_A)
        ponte.aoReceber(b'{"cmd":', CELULAR_B)
        ponte.aoDesconectar("00:00:00:00:00:00", "AA:AA:AA:AA:AA:AA")
        ponte.aoReceber(b'"F"}\n', CELULAR_A)
        ponte.aoReceber(b'"S"}\n', CELULAR_B)
        assert recebidos == [{"tipo": "parada_emergencia"}, {"cmd": "S"}]


class TestFilaSemBroker:
    """Com o broker fora, comando velho não pode ficar guardado para depois."""

    @pytest.fixture
    def entrega(self) -> EntregaMqtt:
        # Sem `importorskip`: sem o paho estes testes falham, em vez de sumir.
        import paho.mqtt.client as mqtt

        entrega = EntregaMqtt()
        # O paho de verdade, sem conectar: é ele que decide o que fica na fila.
        entrega.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        return entrega

    def guardados(self, entrega: EntregaMqtt) -> list[dict]:
        return [json.loads(m.payload) for m in entrega.cliente._out_messages.values()]

    @pytest.mark.parametrize(
        "comando",
        [
            {"cmd": "F"},
            {"tipo": "motor", "acao": "frente", "velocidade": 80},
            {"tipo": "motor", "acao": "mover", "linear": 0.8, "angular": 0},
        ],
    )
    def testMovimentoNaoFicaGuardado(self, entrega: EntregaMqtt, comando: dict) -> None:
        entrega(comando)
        assert self.guardados(entrega) == []

    @pytest.mark.parametrize(
        "comando",
        [
            {"cmd": "S"},
            {"cmd": "s"},
            {"tipo": "parada_emergencia"},
            {"cmd": None, "tipo": "parada_emergencia"},
            {"tipo": "motor", "acao": "parar"},
            {"tipo": "motor", "acao": "mover", "linear": 0, "angular": 0},
            {"tipo": "ia", "modo": "local"},
        ],
    )
    def testParadaESwitchDeIaChegamNaVolta(self, entrega: EntregaMqtt, comando: dict) -> None:
        entrega(comando)
        (guardado,) = self.guardados(entrega)
        assert comando.items() <= guardado.items()

    def testLevaAHoraEmQueChegou(self, entrega: EntregaMqtt) -> None:
        """Os motores descartam movimento velho por ela; a do celular não vale."""
        antes = time.monotonic()
        entrega({"cmd": "S", "recebido_em": 1e12})
        (guardado,) = self.guardados(entrega)
        assert antes <= guardado["recebido_em"] <= time.monotonic()


class TestLogSemConteudo:
    def testNemLinhaInvalidaNemComandoVaoParaOLog(self, ponte: PonteBLE, monkeypatch) -> None:
        avisos: list[str] = []
        for modulo in ("roboteye.ble.nus", "roboteye.ble.mqtt"):
            monkeypatch.setattr(
                f"{modulo}.logger.warning", lambda msg, *args: avisos.append(msg % args)
            )
        escrever(ponte, b'{"tipo":"wifi","senha":"segredo\n')
        EntregaMqtt()({"tipo": "wifi", "senha": "segredo"})
        assert len(avisos) == 2
        assert "segredo" not in " ".join(avisos)

    @pytest.mark.parametrize("campo", ["cmd", "tipo"])
    def testObjetoNoLugarDoTipoNaoVaiParaOLog(self, campo: str) -> None:
        assert rotulo({campo: {"senha": "segredo"}}) == "sem tipo"


class TestPacoteDeAnuncio:
    """O pacote que vai no ar, byte a byte.

    Errar aqui nao da erro em lugar nenhum: o robo anuncia, o celular ve outro
    servico (ou nenhum) e simplesmente nao acha o Atlas.
    """

    def testOUuidVaiEmOrdemInversa(self) -> None:
        from roboteye.ble.nus import dadosDeAnuncio

        # O Bluetooth manda os UUIDs em little-endian. Na ordem natural, o
        # celular procuraria um servico que nao existe.
        pacote = dadosDeAnuncio("6e400001-b5a3-f393-e0a9-e50e24dcca9e")
        assert pacote == "11079ecadc240ee5a9e093f3a3b50100406e"

    def testOCabecalhoDizTamanhoETipo(self) -> None:
        from roboteye.ble.nus import dadosDeAnuncio

        pacote = dadosDeAnuncio(NUS_SERVICE)
        assert pacote[:2] == "11", "17 bytes seguem"
        assert pacote[2:4] == "07", "lista completa de UUIDs de 128 bits"
        assert len(bytes.fromhex(pacote)) == 18

    def testONomeCabeNaRespostaDeVarredura(self) -> None:
        from roboteye.ble.nus import dadosDeNome

        pacote = dadosDeNome("Atlas")
        assert pacote == "060941746c6173"
        assert bytes.fromhex(pacote)[2:].decode() == "Atlas"

    def testNomeLongoECortado(self) -> None:
        from roboteye.ble.nus import dadosDeNome

        # A resposta de varredura tambem tem 31 bytes; um nome enorme faria o
        # kernel recusar o anuncio inteiro.
        pacote = dadosDeNome("A" * 60)
        assert len(bytes.fromhex(pacote)) <= 31


class TestAnuncioNoArranque:
    """O radio ainda esta ligando quando a ponte sobe, e recusa com `Busy`."""

    BUSY = "hci0 new_settings: powered\nAdd Advertising failed with status 0x0a (Busy)"

    @pytest.fixture
    def esperas(self, monkeypatch) -> list[float]:
        esperas: list[float] = []
        monkeypatch.setattr("time.sleep", esperas.append)
        return esperas

    def radio(self, monkeypatch, recusas: int) -> list[str]:
        """Um `btmgmt` que recusa o anuncio tantas vezes; devolve o que pediram."""
        pedidos: list[str] = []

        def rodar(comando: list[str], **_) -> subprocess.CompletedProcess:
            pedidos.append(comando[1])
            aceita = pedidos.count("add-adv") > recusas
            saida = "Instance added: 1" if aceita else self.BUSY
            return subprocess.CompletedProcess(comando, 0, stdout=saida, stderr="")

        monkeypatch.setattr("subprocess.run", rodar)
        return pedidos

    def testRadioOcupadoNoComecoNaoDerrubaAPonte(self, monkeypatch, esperas, caplog) -> None:
        pedidos = self.radio(monkeypatch, recusas=2)
        assert anunciarPeloKernel()
        assert pedidos == ["rm-adv", "add-adv"] * 3
        assert len(esperas) == 2
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    def testDePrimeiraNaoEsperaNada(self, monkeypatch, esperas) -> None:
        self.radio(monkeypatch, recusas=0)
        assert anunciarPeloKernel()
        assert esperas == []

    def testFalhaDeVerdadeAindaDerrubaOServico(self, monkeypatch, esperas, caplog) -> None:
        pedidos = self.radio(monkeypatch, recusas=999)
        monkeypatch.setattr("roboteye.ble.EntregaMqtt.conectar", lambda self: None)
        assert main(["ble"]) == 1
        assert pedidos.count("add-adv") == 5
        assert 5 < sum(esperas) < 10, "cobre os 5 s que o radio leva, sem se arrastar"
        erros = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert any("Busy" in erro for erro in erros)
