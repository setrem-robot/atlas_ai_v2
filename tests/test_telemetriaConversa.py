from roboteye.core.events import (
    AssistantReply,
    ErrorOccurred,
    EventBus,
    SpeechFinished,
    SpeechHeard,
    SpeechStarted,
    ThinkingStarted,
    UserMessage,
)
from roboteye.core.telemetriaConversa import PublicadorMqtt, TelemetriaConversa


def montar(origem=lambda: "pi"):
    saida: list[tuple[str, dict]] = []
    bus = EventBus()
    TelemetriaConversa(
        lambda tipo, dados: saida.append((tipo, dados)),
        modeloIa="atlas-qwen-r2",
        modeloEscuta="vosk-pt-atlas",
        origemIa=origem,
    ).ligar(bus)
    return bus, saida


def test_escuta_publica_numeros_e_nunca_o_texto():
    bus, saida = montar()
    bus.publish(
        SpeechHeard(
            raw="atlas quanto e dois mais dois",
            accepted="quanto e dois mais dois",
            ms=412.6,
            timestamp=10.0,
        )
    )
    bus.publish(SpeechHeard(raw="conversa da sala", accepted=None, ms=90, timestamp=11.0))

    assert saida == [
        (
            "escuta",
            {"ts": 10.0, "aceita": True, "palavras": 6, "ms": 413, "modelo": "vosk-pt-atlas"},
        ),
        (
            "escuta",
            {"ts": 11.0, "aceita": False, "palavras": 3, "ms": 90, "modelo": "vosk-pt-atlas"},
        ),
    ]
    assert "dois" not in str(saida)


def test_turno_do_modelo_mede_ate_falar_e_ate_terminar():
    bus, saida = montar()
    bus.publish(UserMessage(text="oi", timestamp=100.0))
    bus.publish(ThinkingStarted(timestamp=100.1))
    bus.publish(SpeechStarted(text="Oi!", timestamp=102.5))
    bus.publish(SpeechStarted(text="Tudo bem?", timestamp=103.0))
    bus.publish(AssistantReply(text="Oi! Tudo bem?", timestamp=103.2))
    bus.publish(SpeechFinished(timestamp=104.0))

    assert saida == [
        (
            "ia",
            {
                "ts": 103.2,
                "modelo": "atlas-qwen-r2",
                "origem": "pi",
                "ate_falar_s": 2.5,
                "resposta_s": 4.0,
                "palavras": 3,
            },
        )
    ]


def test_resposta_pronta_e_turno_sem_fala_e_erro():
    bus, saida = montar()
    # Conta: sem ThinkingStarted, e a voz nunca tocou — sai quando chega a proxima.
    bus.publish(UserMessage(text="quanto e 2 mais 2", timestamp=0.0))
    bus.publish(AssistantReply(text="Quatro.", timestamp=0.3))
    bus.publish(UserMessage(text="e agora", timestamp=5.0))
    bus.publish(ThinkingStarted(timestamp=5.1))
    bus.publish(ErrorOccurred(message="timeout", source="llm", timestamp=9.0))
    bus.publish(SpeechFinished(timestamp=9.5))  # saudacao/fim sem turno: nada

    assert saida == [
        (
            "ia",
            {
                "ts": 0.3,
                "modelo": "resposta pronta",
                "origem": "pi",
                "ate_falar_s": None,
                "resposta_s": 0.3,
                "palavras": 1,
            },
        ),
        ("ia", {"ts": 9.0, "erro": "llm", "modelo": "atlas-qwen-r2"}),
    ]


def test_publicador_sem_broker_nao_levanta():
    publicar = PublicadorMqtt(host="127.0.0.1", port=1)
    publicar("ia", {"ts": 1.0})
    publicar.fechar()


def test_modelo_e_o_de_quem_respondeu():
    saida: list[tuple[str, dict]] = []
    bus = EventBus()
    TelemetriaConversa(
        lambda tipo, dados: saida.append((tipo, dados)),
        modeloIa=lambda: "reserva",
        modeloEscuta="vosk",
    ).ligar(bus)
    bus.publish(UserMessage(text="oi", timestamp=1.0))
    bus.publish(ThinkingStarted(timestamp=1.1))
    bus.publish(AssistantReply(text="Oi!", timestamp=2.0))
    bus.publish(SpeechFinished(timestamp=3.0))

    assert saida[0][1]["modelo"] == "reserva"
