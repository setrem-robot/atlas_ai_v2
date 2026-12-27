"""Telemetria da escuta e da IA: o robo conta, pelo barramento, como conversou.

Ate aqui a nuvem so recebia a saude do Pi. Este modulo publica mais duas
fontes no mesmo caminho da telemetria (`robo/telemetria/<tipo>`, que o bridge
do Mosquitto ja leva para a VM e o ingestor grava pelo ultimo segmento):

- `escuta`: cada frase que o Vosk transcreveu — se era com o robo, quantas
  palavras, quanto a transcricao levou;
- `ia`: cada resposta — que modelo respondeu (ou se foi resposta pronta, sem
  modelo), em que maquina, quanto levou ate comecar a falar e ate terminar.

**Nunca o texto.** Quem fala com o robo e gente no corredor da faculdade; o que
ela disse nao vai para um banco na nuvem. So numeros e o nome do modelo.

Tolerante como o `ControleRemoto`: sem `paho-mqtt` ou sem broker, nada e
publicado e a conversa segue igual. Os handlers so montam um dict e enfileiram
no cliente MQTT, porque rodam na thread de quem publica o evento.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from roboteye.core.events import (
    AssistantReply,
    ErrorOccurred,
    Event,
    EventBus,
    SpeechFinished,
    SpeechHeard,
    SpeechStarted,
    ThinkingStarted,
    UserMessage,
)
from roboteye.loggingSetup import getLogger

if TYPE_CHECKING:
    from paho.mqtt.client import Client

logger = getLogger(__name__)

#: Prefixo do contrato de telemetria (`roboCommon/topics.py` no orquestrador).
PREFIXO = "robo/telemetria/"

Publicar = Callable[[str, dict], None]


def palavras(texto: str) -> int:
    return len(texto.split())


class TelemetriaConversa:
    """Transforma os eventos de um turno em duas medidas: `escuta` e `ia`."""

    def __init__(
        self,
        publicar: Publicar,
        *,
        modeloIa: str | Callable[[], str],
        modeloEscuta: str,
        origemIa: Callable[[], str | None] = lambda: None,
    ) -> None:
        self.publicar = publicar
        #: Funcao quando ha IA de reserva: quem responde muda com a rede.
        self.modeloIa = modeloIa if callable(modeloIa) else lambda: modeloIa
        self.modeloEscuta = modeloEscuta
        self.origemIa = origemIa
        self.limpar()

    def limpar(self) -> None:
        self.inicio: float | None = None
        self.pensou = False
        self.primeiraFala: float | None = None
        self.resposta: AssistantReply | None = None

    def ligar(self, bus: EventBus) -> None:
        bus.subscribe(self.aoEvento)

    # -- eventos -----------------------------------------------------------
    def aoEvento(self, evento: Event) -> None:
        match evento:
            case SpeechHeard():
                self.publicar(
                    "escuta",
                    {
                        "ts": evento.timestamp,
                        "aceita": evento.accepted is not None,
                        "palavras": palavras(evento.raw),
                        "ms": round(evento.ms),
                        "modelo": self.modeloEscuta,
                    },
                )
            case UserMessage():
                # Resposta anterior que nunca chegou a tocar (voz muda, falha):
                # sai agora, sem o tempo de fala, para nao se perder.
                self.fechar()
                self.inicio = evento.timestamp
            case ThinkingStarted():
                self.pensou = True
            case SpeechStarted() if self.inicio is not None and self.primeiraFala is None:
                self.primeiraFala = evento.timestamp
            case AssistantReply() if self.inicio is not None:
                self.resposta = evento
            case SpeechFinished():
                self.fechar(fim=evento.timestamp)
            case ErrorOccurred(source=fonte) if self.inicio is not None and fonte in (
                "llm",
                "assistant",
            ):
                self.publicar(
                    "ia", {"ts": evento.timestamp, "erro": fonte, "modelo": self.modeloIa()}
                )
                self.limpar()

    def fechar(self, fim: float | None = None) -> None:
        """Publica o turno em andamento, se ele ja tem resposta."""
        if self.inicio is None or self.resposta is None:
            return
        inicio, falou = self.inicio, self.primeiraFala
        self.publicar(
            "ia",
            {
                "ts": self.resposta.timestamp,
                "modelo": self.modeloIa() if self.pensou else "resposta pronta",
                "origem": self.origemIa() if self.pensou else "pi",
                "ate_falar_s": round(falou - inicio, 2) if falou is not None else None,
                "resposta_s": round((fim or self.resposta.timestamp) - inicio, 2),
                "palavras": palavras(self.resposta.text),
            },
        )
        self.limpar()


class PublicadorMqtt:
    """Publica `{tipo: payload}` em `robo/telemetria/<tipo>`. Nunca levanta."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 1883) -> None:
        self.cliente: Client | None = None
        try:
            import paho.mqtt.client as mqtt

            cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="roboteye-telemetria")
            cliente.connect_async(host, port, keepalive=30)
            cliente.loop_start()
            self.cliente = cliente
            logger.info("telemetria da conversa em %s* (%s:%d)", PREFIXO, host, port)
        except Exception as exc:
            # Amplo de proposito: sem broker o robo conversa igual, so nao conta.
            logger.debug("sem telemetria da conversa: %s", exc)

    def __call__(self, tipo: str, payload: dict) -> None:
        if self.cliente is None:
            return
        try:
            self.cliente.publish(PREFIXO + tipo, json.dumps(payload), qos=0)
        except Exception as exc:
            logger.debug("telemetria %s descartada: %s", tipo, exc)

    def fechar(self) -> None:
        if self.cliente is not None:
            self.cliente.loop_stop()
            self.cliente.disconnect()
            self.cliente = None
