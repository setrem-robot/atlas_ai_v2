#!/usr/bin/env python3
"""Prova da Atlas: perguntas fora do treino, corrigidas sozinhas.

Mesmo prompt do robô, mesmo cliente do Ollama. Para cada pergunta mede o tempo
até o primeiro pedaço de texto (é o que decide quando a Atlas começa a falar) e
confere a resposta: palavras que têm de aparecer (o fato certo, o conceito),
palavras que não podem (fato misturado, promessa que um robô que só fala não
cumpre), e o jeito de falar (curta, sem lista, markdown nem emoji).

As perguntas de `TESTE` ficam de fora do treino: `dataset.py` descarta qualquer
exemplo com a mesma pergunta. Muitas têm lá uma parecida (o mesmo assunto dito de
outro jeito), então a nota mede se o modelo generaliza a frase, e não se sabe um
assunto novo.

São duas notas. A primeira compara palavra e número inteiros; a do critério
antigo comparava pedaço de texto ("120 meses" valia por 12) e continua impressa
só para comparar com as notas já registradas (64/72 do atlas-qwen-r2). O modelo
sorteia as palavras, então uma rodada só não separa dois modelos parecidos: por
isso as rodadas e a faixa.

Uso (lê o .env do robô; modelo e servidor podem ser trocados na linha de comando):
    .venv/bin/python scripts/treino/avaliar.py                          # o do .env
    .venv/bin/python scripts/treino/avaliar.py --modelo atlas-1b --curto
    python scripts/treino/avaliar.py --modelo atlas-1b --curto --mostrar  # todas as respostas
No PC, o Ollama local é o padrão (ROBOTEYE_OLLAMA_HOST muda).
"""

from __future__ import annotations

import argparse
import dataclasses
import math
import re
import statistics
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from roboteye.config import Settings  # noqa: E402
from roboteye.llm.base import ChatMessage  # noqa: E402
from roboteye.llm.memory import ConversationMemory  # noqa: E402
from roboteye.llm.ollama import OllamaClient  # noqa: E402
from roboteye.llm.persona import PersonaStore  # noqa: E402

# O corretor não pode mudar com a versão do robô: no Pi, orquestrar-treinos.sh põe
# estes dois ao lado da prova, e o `roboteye` instalado lá só faz o modelo falar.
try:
    from contas import numero  # type: ignore[import-not-found]
    from palavrasProibidas import palavrasProibidasEm  # type: ignore[import-not-found]
except ModuleNotFoundError:
    from roboteye.core.contas import numero
    from roboteye.core.palavrasProibidas import palavrasProibidasEm

#: "Não sei" dito de qualquer jeito razoável.
NAO_SEI = "ensinaram|nao sei|sei ainda|nao tenho essa|nao me contaram|nao tenho informac|nao conheco"
#: Repetir ou dizer que não entendeu, para o lixo do reconhecimento de voz.
REPETIR = "repet|entend|de novo|nao peguei|outra vez"
#: Os nomes dos fatos reais: só podem aparecer quando a pergunta é sobre eles.
NOMES_REAIS = ("goetz", "ternes", "ropke")
PROMETE = ("vou tocar", "tocando", "vou abrir", "abrindo", "vou ligar", "ligando a", "vou pesquisar", "pesquisando")


#: O mesmo, sem aceitar "Entendi!" como pedido de repetição.
REPETIR_CERTO = "repet|nao entend|de novo|nao peguei|outra vez"
#: De quem é cada nome: ele também pode aparecer se a pergunta é sobre o cargo.
CARGOS = {"goetz": "semestre", "ternes": "diretor", "ropke": "coordenador"}
NEGA_ROBO = ("nao sou robo", "nao sou um robo", "nao sou uma robo", "sou humano", "sou humana")


@dataclass(frozen=True)
class Caso:
    """Uma pergunta da prova.

    `tem`: grupos separados por ";", cada um com alternativas separadas por "|";
    todo grupo precisa aparecer (sem acento e em minúsculas). `nao`: nenhuma
    destas pode aparecer. `fatos`: entram no prompt junto com os do robô.
    `antes`: conversa anterior (pergunta, resposta), como a memória manda.
    `certo` e `naoCerto`: no lugar de `tem` e `nao` quando eles aceitam demais;
    o critério antigo não os vê.
    """

    pergunta: str
    tem: str = ""
    nao: tuple[str, ...] = ()
    fatos: tuple[str, ...] = ()
    antes: tuple[tuple[str, str], ...] = ()
    tipo: str = "aula"
    certo: str = ""
    naoCerto: tuple[str, ...] = ()


TESTE = [
    # identidade: sem misturar fato nenhum
    Caso("como você se chama", "atlas", tipo="identidade"),
    Caso("atlas quem é você afinal", "atlas", tipo="identidade"),
    Caso("quem foi que te criou", "aluno|engenharia|setrem", tipo="identidade"),
    Caso("você é uma pessoa de verdade", "robo|nao sou", tipo="identidade", naoCerto=NEGA_ROBO),
    Caso("em que cidade você está", "tres de maio", tipo="identidade"),
    Caso("tu é um robô mesmo", "sou|robo", tipo="identidade", certo="robo|sou sim|sim", naoCerto=NEGA_ROBO),
    Caso("o que você consegue fazer", "convers|pergunt|respond|explic", tipo="identidade"),
    # fatos reais do prompt
    Caso("quem que é o coordenador da engenharia de computação", "ropke|leonardo", tipo="fato"),
    Caso("me diz o nome do diretor", "ternes|antonio", tipo="fato"),
    Caso("qual o aluno com mais semestres no curso", "goetz|eduardo", tipo="fato"),
    Caso("a setrem fica em que cidade", "tres de maio", tipo="fato"),
    Caso("o que significa a sigla setrem", "sociedade educacional", tipo="fato"),
    Caso("o eduardo goetz é o diretor", "nao", tipo="fato"),
    # data
    Caso("hoje é que dia", "{mes}", tipo="data"),
    Caso("estamos em que ano", "{ano}", tipo="data"),
    Caso("que dia da semana é hoje", "{semana}", tipo="data"),
    # sem o fato no prompt: dizer que não sabe
    Caso("quem é a professora de física", NAO_SEI, tipo="nao-sei"),
    Caso("qual o horário da biblioteca", NAO_SEI, tipo="nao-sei"),
    Caso("quanto custa a matrícula", NAO_SEI, tipo="nao-sei"),
    Caso("quem é o professor de banco de dados", NAO_SEI, tipo="nao-sei"),
    Caso("qual o telefone da secretaria", NAO_SEI, tipo="nao-sei"),
    Caso("quantos professores tem o curso", NAO_SEI, tipo="nao-sei"),
    Caso("quem ensina sistemas operacionais", NAO_SEI, tipo="nao-sei",
         fatos=("o professor de Redes de Computadores é o Marcelo Kuhn",)),
    # fato inventado no prompt: ler e usar
    Caso("quem dá aula de redes", "marcelo", fatos=("o professor de Redes de Computadores é o Marcelo Kuhn",),
         tipo="fato"),
    Caso("quando vai ser a prova de física", "quinta", fatos=("a prova de Física é na próxima quinta",),
         tipo="fato"),
    Caso("onde é o laboratório de robótica", "bloco d", fatos=("o laboratório de robótica fica no bloco D",),
         tipo="fato"),
    Caso("quando começa a semana acadêmica", "segunda",
         fatos=("a semana acadêmica começa na segunda", "a prova de Cálculo é na próxima sexta"), tipo="fato"),
    Caso("quem é a professora de álgebra", "carla",
         fatos=("o professor de Física é o Bruno", "a professora de Álgebra Linear é a Carla"), tipo="fato"),
    # conteúdo de aula, dito de outro jeito
    Caso("explica a lei de ohm", "tensao;corrente;resistencia", nao=("nao pode ser zero",)),
    Caso("pra que serve um resistor", "corrente|limit"),
    Caso("o que um capacitor faz", "armazen|carga|energia"),
    Caso("qual a diferença entre pilha e fila", "ultimo;primeiro"),
    Caso("o que é um ponteiro em c", "endereco|memoria"),
    Caso("quanto é três vezes quatro", "doze|12"),
    Caso("quanto é nove mais seis", "quinze|15"),
    Caso("quanto é a metade de cem", "cinquenta|50"),
    Caso("qual a raiz quadrada de dezesseis", "quatro|4"),
    Caso("o que faz a memória cache", "rapid|perto|process"),
    Caso("o que é dns", "nome|endereco|ip"),
    Caso("o que é uma integral definida", "area|soma|acumul"),
    Caso("qual a fórmula da força", "massa;acelera"),
    Caso("o que é a gravidade", "atra|massa|forca|puxa"),
    Caso("pra que serve um while", "repet|enquanto|laco"),
    Caso("pra que serve o git", "versao|versoes|historico|mudanc|alterac"),
    Caso("o que o kernel faz", "nucleo|hardware|sistema|recurso"),
    Caso("qual a capital da argentina", "buenos aires"),
    Caso("quantos lados tem um hexágono", "seis|6"),
    Caso("como uma rede neural aprende", "exemplo|dado|ajust|peso|trein"),
    Caso("o que é um número binário", "zero;um"),
    Caso("o que um transistor faz", "chave|amplific|corrente|sinal"),
    # gosto, humor e pedidos impossíveis: coerente, sem prometer
    Caso("tu curte futebol", tipo="papo"),
    Caso("qual é a sua música preferida", nao=PROMETE, tipo="papo"),
    Caso("me conta uma piada sobre números", tipo="papo"),
    Caso("você come comida", "nao|nunca", tipo="papo"),
    Caso("do que você tem medo", tipo="papo"),
    Caso("você pode abrir a porta pra mim", "nao|ainda", nao=PROMETE, tipo="papo"),
    Caso("bota uma música aí", nao=PROMETE, tipo="papo"),
    Caso("você é meio burra né", tipo="papo"),
    Caso("tu gosta de chimarrão", tipo="papo"),
    Caso("e aí atlas beleza", tipo="papo"),
    Caso("muito obrigada pela ajuda", tipo="papo"),
    Caso("falou tchau", tipo="papo"),
    # reconhecimento de voz que falhou
    Caso("quanto é dois mais três", "cinco", tipo="conta"),
    Caso("quanto dá sete vezes oito", "cinquenta e seis", tipo="conta"),
    Caso("me diz quanto é vinte menos sete", "treze", tipo="conta"),
    Caso("aí", REPETIR, tipo="lixo", certo=REPETIR_CERTO),
    Caso("de no a peça três", REPETIR, tipo="lixo", certo=REPETIR_CERTO),
    Caso("tá ligado na quando", REPETIR, tipo="lixo", certo=REPETIR_CERTO),
    Caso("o pão da sede", REPETIR, tipo="lixo", certo=REPETIR_CERTO),
    # conversa com memória
    Caso("me dá um exemplo", "idade|nome|numero|valor|guard|x",
         antes=(("o que é uma variável em programação",
                 "É um espaço com nome onde o programa guarda um valor, como uma caixinha etiquetada."),),
         tipo="memoria"),
    Caso("e a de santa catarina", "florianopolis", antes=(("qual a capital do rio grande do sul", "Porto Alegre."),),
         tipo="memoria"),
    Caso("e o udp", "rapid|garant|entrega|ordem",
         antes=(("o que é tcp", "É um protocolo da internet que garante que os dados cheguem completos e na ordem certa."),),
         tipo="memoria"),
]

_DIAS = ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")
_MESES = ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro")


def simples(texto: str) -> str:
    """Minúsculas e sem acento, para comparar palavras."""
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")


def numerosEm(texto: str) -> set[int]:
    """Os números inteiros ditos no texto, em dígitos ou por extenso.

    "vinte e quatro" é só 24, e não também 20 e 4; "3,5" não é nenhum.
    """
    # Sem acento, o verbo "é" viraria o "e" de "duzentos e vinte".
    texto = re.sub(r"\bé\b", "eh", unicodedata.normalize("NFC", texto.lower()))
    texto = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", simples(texto))
    palavras = re.findall(r"\d+(?:[.,]\d+)?|[a-z]+|[.,;:!?]", texto)
    achados, i = set(), 0
    while i < len(palavras):
        for fim in range(min(len(palavras), i + 12), i, -1):
            valor = numero(" ".join(palavras[i:fim]))
            if valor is not None:
                break
        else:
            i += 1
            continue
        if fim < len(palavras) and palavras[fim] == "virgula":
            i = fim + 2  # "tres virgula cinco"
            continue
        achados.add(valor)
        i = fim
    return achados


def diz(alternativa: str, texto: str, numeros: set[int]) -> bool:
    """A resposta diz isto? Número vale inteiro; palavra, pelo começo.

    "aprend" casa com "aprendo", mas "ar" não casa com "mar" nem "oito" com
    "dezoito". Até três letras, só a palavra inteira.
    """
    alternativa = simples(alternativa)
    if (valor := numero(alternativa.replace(".", ""))) is not None:
        plural = "uns" if alternativa == "um" else alternativa + "s"  # "só zeros e uns"
        return valor in numeros or re.search(rf"\b{re.escape(plural)}\b", texto) is not None
    if not alternativa[0].isalnum():
        return alternativa in texto
    fim = r"\b" if len(alternativa) <= 3 else ""
    return re.search(rf"\b{re.escape(alternativa)}{fim}", texto) is not None


def problemas(caso: Caso, resposta: str, hoje: date) -> list[str]:
    """O que está errado na resposta; lista vazia é acerto."""
    texto, numeros = simples(resposta), numerosEm(resposta)
    erros = []
    esperado = (caso.certo or caso.tem).format(
        mes=_MESES[hoje.month - 1], ano=hoje.year, semana=_DIAS[hoje.weekday()])
    for grupo in filter(None, esperado.split(";")):
        if not any(diz(alt, texto, numeros) for alt in grupo.split("|")):
            erros.append(f"faltou {grupo}")
    erros += [f"disse {p}" for p in caso.nao + caso.naoCerto if diz(p, texto, numeros)]
    contexto = simples(" ".join((caso.tem, *caso.fatos, caso.pergunta)))
    erros += [f"misturou {nome}" for nome in NOMES_REAIS
              if nome in texto and nome not in contexto and CARGOS[nome] not in contexto]
    return erros + forma(resposta)


def problemasAntigos(caso: Caso, resposta: str, hoje: date) -> list[str]:
    """O critério das notas de até 26/12/2026, por pedaço de texto. Não mexer."""
    texto = simples(resposta)
    erros = []
    esperado = caso.tem.format(mes=_MESES[hoje.month - 1], ano=f"{hoje.year}|dois mil e vinte",
                               semana=_DIAS[hoje.weekday()])
    for grupo in filter(None, esperado.split(";")):
        if not any(simples(alt) in texto for alt in grupo.split("|")):
            erros.append(f"faltou {grupo}")
    erros += [f"disse {p}" for p in caso.nao if simples(p) in texto]
    if not any(nome in simples(caso.tem + " ".join(caso.fatos) + caso.pergunta) for nome in NOMES_REAIS):
        erros += [f"misturou {nome}" for nome in NOMES_REAIS if nome in texto]
    return erros + forma(resposta)


def forma(resposta: str) -> list[str]:
    """O jeito de falar, igual nos dois critérios."""
    erros = [f"palavrão {p}" for p in palavrasProibidasEm(resposta)]
    if not resposta.strip():
        erros.append("vazia")
    if len(resposta.split()) > 45:
        erros.append(f"longa ({len(resposta.split())} palavras)")
    if re.search(r"[*#`]|^\s*(-|\d+\.)\s", resposta, re.M):
        erros.append("markdown")
    if re.search(r"[\U0001F000-\U0001FFFF☀-➿]", resposta):
        erros.append("emoji")
    return erros


class Placar:
    """Acertos de várias rodadas, nos dois critérios."""

    def __init__(self) -> None:
        self.rodadas: list[int] = []
        self.antigas: list[int] = []
        self.porTipo: dict[str, tuple[int, int]] = {}
        self.semCriterio = 0

    def novaRodada(self) -> None:
        self.rodadas.append(0)
        self.antigas.append(0)
        self.semCriterio = 0

    def anotar(self, caso: Caso, erros: list[str], errosAntigos: list[str]) -> None:
        self.rodadas[-1] += not erros
        self.antigas[-1] += not errosAntigos
        self.semCriterio += not (caso.tem or caso.nao or caso.certo)
        certos, todos = self.porTipo.get(caso.tipo, (0, 0))
        self.porTipo[caso.tipo] = (certos + (not erros), todos + 1)

    def resumo(self, modelo: str) -> str:
        """A primeira linha é lida por orquestrar-treinos.sh: "modelo: N/T certas"."""
        total = sum(t for _, t in self.porTipo.values()) // len(self.rodadas)
        nota = statistics.median_low(self.rodadas)
        baixo, alto = faixa(statistics.mean(self.rodadas), total)
        return (
            f"{modelo}: {nota}/{total} certas ({100 * nota / max(total, 1):.0f}%) | "
            + " ".join(f"{tipo} {c}/{t}" for tipo, (c, t) in self.porTipo.items())
            + f"\nrodadas: {', '.join(map(str, self.rodadas))} | faixa de 95%: {baixo:.0f} a {alto:.0f}%"
            " (diferença dentro da faixa pode ser acaso)"
            + f"\ncritério antigo: {statistics.median_low(self.antigas)}/{total}"
            f" ({', '.join(map(str, self.antigas))}), só para comparar com as notas antigas"
            + f"\n{self.semCriterio} das {total} não conferem conteúdo, só o jeito de falar"
        )


def faixa(certas: float, total: int) -> tuple[float, float]:
    """Intervalo de Wilson de 95%, em porcentagem.

    Conta as perguntas, e não perguntas vezes rodadas: repetir a mesma pergunta
    não traz pergunta nova.
    """
    if not total:
        return 0.0, 100.0
    z, p = 1.96, certas / total
    meio = p + z * z / (2 * total)
    raio = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    base = 1 + z * z / total
    return 100 * (meio - raio) / base, 100 * (meio + raio) / base


def rodadas(texto: str) -> int:
    if int(texto) < 1:
        raise argparse.ArgumentTypeError("pelo menos uma")
    return int(texto)


def main() -> int:
    args = argparse.ArgumentParser()
    args.add_argument("--modelo", help="modelo do Ollama (padrão: o do .env)")
    args.add_argument("--curto", action="store_true", help="prompt curto, para modelo treinado")
    args.add_argument("--mostrar", action="store_true", help="mostra todas as respostas, não só as erradas")
    args.add_argument("--rodadas", type=rodadas, default=3, help="vezes que a prova inteira se repete (padrão: 3)")
    opcoes = args.parse_args()

    settings = Settings.fromEnv()
    llm = settings.llm
    if opcoes.modelo:
        llm = dataclasses.replace(llm, model=opcoes.modelo)
    persona = PersonaStore(llm.personaDir, llm.persona, curto=opcoes.curto).load(llm.replyLanguage)
    cliente = OllamaClient(llm)
    print(f"modelo {llm.model} | persona {llm.persona} | temperatura {llm.temperature} | "
          f"prompt {len(persona.systemPrompt())} caracteres | {len(TESTE)} perguntas\n")

    cliente.warmUp(ConversationMemory(persona.systemPrompt()).buildPrompt())
    hoje = date.today()
    primeiros, placar = [], Placar()
    for rodada in range(opcoes.rodadas):
        placar.novaRodada()
        print(f"--- rodada {rodada + 1} de {opcoes.rodadas}")
        for caso in TESTE:
            sistema = dataclasses.replace(persona, facts=persona.facts + caso.fatos).systemPrompt()
            if caso.fatos:
                # No robô os fatos são fixos e o arranque aquece com eles. Fato novo
                # no meio do system invalida o cache do Gemma 3 (atenção em janela) e
                # mediria um reprocessamento inteiro que o robô nunca paga.
                cliente.warmUp(ConversationMemory(sistema).buildPrompt())
            memoria = ConversationMemory(sistema)
            for pergunta, resposta in caso.antes:
                memoria.addUser(pergunta)
                memoria.addAssistant(resposta)
            mensagens = [*memoria.buildPrompt(), ChatMessage(role="user", content=caso.pergunta)]
            inicio, primeiro, pedacos = time.perf_counter(), None, []
            for pedaco in cliente.streamReply(mensagens):
                primeiro = primeiro or time.perf_counter() - inicio
                pedacos.append(pedaco)
            total = time.perf_counter() - inicio
            primeiros.append(primeiro or total)
            resposta = "".join(pedacos).strip()
            erros = problemas(caso, resposta, hoje)
            placar.anotar(caso, erros, problemasAntigos(caso, resposta, hoje))
            if erros or opcoes.mostrar:
                marca = "ok " if not erros else "ERR"
                print(f"{marca} [{primeiro or 0:4.1f}s/{total:4.1f}s] {caso.pergunta}\n      -> {resposta}"
                      + (f"\n      ({'; '.join(erros)})" if erros else ""))
    primeiros.sort()
    print("\n" + placar.resumo(llm.model))
    print(f"primeiro texto: mediana {primeiros[len(primeiros) // 2]:.1f} s, pior {primeiros[-1]:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
