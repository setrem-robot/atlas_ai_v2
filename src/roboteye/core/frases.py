"""O que o robô mostra na tela quando algo dá errado.

Quem está na frente dele não sabe o que é PortAudio nem Ollama, e não tem o que
fazer com um endereço de rede. Na tela vai uma frase curta e fixa; o motivo de
verdade, com a exceção, vai para o log. As frases moram aqui, e não em quem
falha, para nenhum texto de exceção ter caminho até a legenda.
"""

from __future__ import annotations

#: Por origem do `ErrorOccurred`. O que não estiver aqui (IA, assistente) é uma
#: pergunta que ficou sem resposta.
ERROS = {
    "speech": "Não consegui falar agora",
    "hearing": "Não consigo ouvir agora",
}
ERRO_AO_RESPONDER = "Não consegui responder agora"

#: Serve para a ida e para a volta: caiu para a voz reserva, ou voltou dela.
AVISOS = {"speech": "Minha voz mudou um pouco"}


def fraseDoErro(origem: str) -> str:
    return ERROS.get(origem, ERRO_AO_RESPONDER)


def fraseDoAviso(origem: str) -> str:
    """Vazia quando o aviso só interessa a quem lê o log."""
    return AVISOS.get(origem, "")
