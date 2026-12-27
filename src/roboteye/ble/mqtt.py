"""Onde o comando vai depois de chegar pelo Bluetooth.

O Pi recebe o Bluetooth direto e este modulo publica cada linha, sem
interpretar, em `robo/comando/entrada`.

O topico e o contrato do outro repositorio (`roboCommon/topics.py`). Mudar o
nome aqui sem mudar la faz o robo aceitar comandos e nao mover nada.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from roboteye.loggingSetup import getLogger

if TYPE_CHECKING:
    from paho.mqtt.client import Client

logger = getLogger(__name__)

#: O topico onde os comandos do app entram no barramento do robo.
TOPICO_ENTRADA = "robo/comando/entrada"


def ehMovimento(comando: dict) -> bool:
    """Se o comando poe (ou mantem) o robo andando. Parar nao conta."""
    # `cmd` nulo e como se nao viesse: e assim que o roteador le.
    if comando.get("cmd") is not None:
        return str(comando["cmd"]).upper() != "S"
    if comando.get("tipo") != "motor" or comando.get("acao") == "parar":
        return False
    parado = not comando.get("linear") and not comando.get("angular")
    return not (comando.get("acao") == "mover" and parado)


class EntregaMqtt:
    """Publica no broker local o que chegou pelo Bluetooth."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 1883,
        topico: str = TOPICO_ENTRADA,
        clientId: str = "roboteye-ble",
    ) -> None:
        self.host = host
        self.port = port
        self.topico = topico
        self.clientId = clientId
        self.cliente: Client | None = None

    def conectar(self) -> None:
        """Liga ao broker e passa a reconectar sozinho se ele cair."""
        import paho.mqtt.client as mqtt

        cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.clientId)
        # `loop_start` poe a reconexao numa thread propria: sem isso, um broker
        # que reinicia deixaria o Bluetooth funcionando e os motores mudos, sem
        # nada no log dizendo por que.
        cliente.connect_async(self.host, self.port, keepalive=30)
        cliente.loop_start()
        self.cliente = cliente
        logger.info("publicando comandos em %s (%s:%d)", self.topico, self.host, self.port)

    def fechar(self) -> None:
        if self.cliente is not None:
            self.cliente.loop_stop()
            self.cliente.disconnect()
            self.cliente = None

    def __call__(self, comando: dict) -> None:
        """Entrega um comando. Assinatura combinada com `PonteBLE`."""
        if self.cliente is None:
            logger.warning("sem conexao com o broker; comando descartado: %s", rotulo(comando))
            return
        # Movimento em QoS 0: sem broker, o paho o descarta em vez de guardar.
        # Guardado, um "frente" de minutos atras era entregue quando o broker
        # voltava, e o robo andava sozinho. Perder um nao faz falta: o app o
        # repete a cada 300 ms com o dedo no botao.
        #
        # O resto vai em QoS 1. Uma parada perdida e o robo seguindo em frente,
        # e entregue atrasada ela so para quem ja devia estar parado.
        #
        # `recebido_em` e o contrato com os motores, que descartam movimento com
        # 1 s ou mais. Vale o relogio do Pi: o que vier do celular e trocado.
        carimbado = {**comando, "recebido_em": time.monotonic()}
        qos = 0 if ehMovimento(comando) else 1
        self.cliente.publish(self.topico, json.dumps(carimbado), qos=qos)


def rotulo(comando: dict) -> str:
    """O que cabe no log: o tipo do comando, nunca o conteudo.

    Uma linha do celular pode trazer senha de Wi-Fi ou texto de alguem, e o
    journal guarda isso por semanas.
    """
    for valor in (comando.get("cmd"), comando.get("tipo")):
        # So texto: um objeto aqui levaria o conteudo dele para o log.
        if isinstance(valor, str) and valor:
            return valor[:20]
    return "sem tipo"
