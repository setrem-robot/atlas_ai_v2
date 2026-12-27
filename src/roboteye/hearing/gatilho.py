"""Decide se o que foi ouvido era para o robo.

Um microfone aberto numa sala escuta a sala inteira. Sem filtro, a Atlas
responderia a conversa alheia, ao professor explicando outra coisa e a propria
apresentacao sobre ela — falando por cima de todos.

O filtro e o nome dela. "Atlas, quantos alunos tem o curso?" e uma pergunta; a
mesma frase sem o nome e alguem conversando perto do robo.

**Mas ninguem fala assim.** O natural — e o que uma crianca faz — e chamar,
esperar o robo olhar, e so entao perguntar: "Atlas!" ... "quanto e dois mais
dois?". Exigir o nome em toda frase transformava a segunda metade dessa conversa
em silencio, e quem estava falando concluia que o robo tinha quebrado.

Por isso o nome abre uma **janela**: depois de ser chamada, a Atlas aceita a
proxima frase sem exigir o nome de novo. A janela fecha sozinha em alguns
segundos, para o robo nao passar a responder a sala inteira depois de ter sido
chamado uma vez.

E texto puro, sem audio e sem modelo, para poder ser testado como qualquer outra
funcao — o que importa aqui e a regra, nao o reconhecimento.
"""

from __future__ import annotations

import re
import time
import unicodedata

from roboteye.core.humor import soRiu, xingou

#: Palavras que costumam vir grudadas no nome e nao fazem parte da pergunta. So
#: inteiras: cortando pelo comeco do texto, "perguntaram quem e voce" chegava ao
#: modelo como "ram quem e voce".
_RESTOS = re.compile(r"(?:(?:me diga|diga|responda|por favor|pergunta)\b[\s,.?!]*)+", re.IGNORECASE)

#: O que se diz a alguem com o nome no fim: "muito obrigado, Atlas". Precisa ser
#: a frase inteira, senao o fim da conversa dos outros viraria assunto com ela.
#: "Oi, Atlas" fica de fora de proposito: isso e chamar, e a pergunta vem depois.
_CORTESIA = re.compile(
    r"(?:(?:muito|me|ta|ok|entao|ah|mas) )*"
    r"(?:obrigad[oa]|brigad[oa]|valeu|tchau|desculp[ae]|perdao|foi mal"
    r"|bom dia|boa (?:tarde|noite)|ate (?:mais|logo|amanha))"
    r"(?: (?:tchau|viu|mesmo|entao|valeu))*"
)

#: Quanto tempo o robo continua ouvindo depois de ser chamado. Oito segundos
#: cobrem "Atlas!" seguido de alguem pensando na pergunta; muito mais que isso e
#: o robo respondendo a conversa que veio depois.
JANELA_S = 8.0


class Conversa:
    """Lembra que a Atlas foi chamada ha pouco.

    Guardar isto num objeto, e nao numa variavel global, e o que permite testar a
    janela sem esperar em tempo real: quem chama informa o instante.
    """

    def __init__(self, janelaS: float = JANELA_S) -> None:
        self.janela = janelaS
        self.ate = 0.0

    def aberta(self, agora: float | None = None) -> bool:
        return (agora if agora is not None else time.monotonic()) < self.ate

    def abrir(self, agora: float | None = None) -> None:
        self.ate = (agora if agora is not None else time.monotonic()) + self.janela

    def fechar(self) -> None:
        self.ate = 0.0


def dirigidoAoRobo(
    texto: str,
    palavra: str,
    *,
    conversa: Conversa | None = None,
    agora: float | None = None,
) -> str | None:
    """Devolve a pergunta, ja sem o nome do robo, ou None se nao era com ele.

    Com `palavra` vazia tudo passa: e o modo de quem esta testando, ou de um
    robo numa sala silenciosa.

    Com `conversa`, o nome abre uma janela: a frase seguinte e aceita sem ele.
    """
    limpo = texto.strip()
    if not limpo:
        return None
    if not palavra.strip():
        return limpo

    # Procurar o nome no proprio texto, e nao numa lista de palavras a parte: um
    # hifen ("guarda-chuva") fazia as duas contagens discordarem, e o corte caia
    # no lugar errado.
    alvo = simplificar(palavra).strip()
    limpo = unicodedata.normalize("NFC", limpo)
    nome = next((p for p in re.finditer(r"\w+", limpo) if simplificar(p.group()) == alvo), None)

    if nome is None:
        # Sem o nome, so passa quem chegou dentro da janela — e responder fecha
        # a janela, para a conversa ao lado nao emendar na proxima frase.
        if conversa is not None and conversa.aberta(agora):
            conversa.fechar()
            return limpo
        return None

    if conversa is not None:
        conversa.abrir(agora)

    # Tudo que veio depois do nome e a pergunta. Antes dele costuma ser o final
    # de outra frase ("...entao a gente pergunta, Atlas, quantos alunos tem?").
    pergunta = limpo[nome.end() :].strip(" ,.?!")
    if resto := _RESTOS.match(pergunta):
        pergunta = pergunta[resto.end() :]
    if not pergunta:
        antes = limpo[: nome.start()].strip(" ,.?!")
        if _CORTESIA.fullmatch(" ".join(simplificar(antes).split())):
            return antes

    # So o nome, sem mais nada, e alguem chamando. Com a janela aberta, o certo e
    # ficar esperando a pergunta — responder "atlas" faria ela falar por cima de
    # quem ainda ia perguntar.
    if not pergunta:
        return None if conversa is not None else limpo
    return pergunta


def simplificar(texto: str) -> str:
    """Sem acento, sem pontuacao e em minusculas — o Vosk erra os tres."""
    semAcento = "".join(
        letra
        for letra in unicodedata.normalize("NFD", texto.lower())
        if unicodedata.category(letra) != "Mn"
    )
    return re.sub(r"[^\w\s]", " ", semAcento)


#: Uma palavra só que ainda é conversa: cumprimento, agradecimento, resposta.
UMA_PALAVRA_QUE_VALE = frozenset(
    {"oi", "ola", "opa", "obrigado", "obrigada", "valeu", "tchau", "sim", "nao", "beleza"}
    | {"desculpa", "desculpe", "perdao", "piada", "ajuda", "horas"}
)


def pareceRuido(pergunta: str) -> bool:
    """Uma palavra solta que não é conversa ("aí", "um", "de").

    É o que o Vosk tira de um barulho logo depois do "Atlas": mandada ao modelo
    de 1B, vira um despejo dos fatos da memória, e essa resposta no histórico
    ensina o modelo a responder assim todas as perguntas seguintes (visto no
    Pi: "aí" -> "Atlas, o Eduardo Goetz está no décimo catorze semestre...").
    """
    palavras = simplificar(pergunta).split()
    if len(palavras) != 1 or palavras[0] in UMA_PALAVRA_QUE_VALE:
        return False
    # Ofensa e risada tem resposta pronta, que nao passa pelo modelo.
    return not (xingou(pergunta) or soRiu(pergunta))
