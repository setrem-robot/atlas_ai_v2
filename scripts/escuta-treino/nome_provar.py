#!/usr/bin/env python3
"""A tabela do detector do nome: só o Vosk contra os dois juntos, com a classe do robô.

Passa `banco/` pelas cenas de `nome_cenas.py` e, se houver, a fala alheia do FLEURS
(pt_br, parte de teste, CC BY 4.0: só para medir, nunca para treinar), tudo em
blocos de 30 ms. As vozes `cadu` e `faber` ficam de fora: a rede treinou com elas.

O que o Vosk ouviu fica em `vosk-nome.jsonl`, e só isso é retomável (é o demorado):
apague o arquivo se mudar de modelo do Vosk, as cenas ou o banco.

Uso:  python nome_provar.py --pasta DIR --vosk DIR_VOSK_PT_ATLAS --ruido RUIDO_DO_PI.wav \\
          [--fleurs DIR_WAVS] [--pesos nome-atlas.npz]
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np
from gerar_audio import lerFrases
from nome_cenas import AQUI, CENAS, EXTRATORES, TAXA, filtrar, ler, montar, pcm, rms, semente

from roboteye.hearing import nomeSom
from roboteye.hearing.microfone import BLOCO
from roboteye.hearing.nome import NomeNoParcial
from roboteye.hearing.nomeSom import PASSO, NomeConferido, SomDoNome

TREINO = ("cadu", "faber")
CALADO_S = 2.0  # o detector precisa de 1,8 s de som antes da primeira nota
FRASES = lerFrases(AQUI / "frases-nome.tsv")


def montarSom(pasta: Path, ruido: np.ndarray, fleurs: Path | None, chave: list):
    """(som, fim da fala) de uma chave: [cena, voz, n], ou ["fleurs", arquivos...]."""
    if chave[0] != "fleurs":
        cena, voz, n = chave
        fala = ler(pasta / "banco" / voz / f"{n:03d}.wav")
        return montar(fala, cena, ruido, semente(cena, "novo", voz, n))
    import soundfile

    partes = []
    for nome in chave[1:]:
        y, taxa = soundfile.read(fleurs / nome, dtype="float32")
        assert taxa == TAXA, nome
        partes += [y * (0.03 / rms(y)), np.zeros(TAXA, np.float32)]
    return filtrar(np.concatenate(partes)), 0.0


def ouvirComVosk(modelo, som: np.ndarray) -> list[tuple[float, str]]:
    """Quando o nome apareceu no parcial ("nome") e quando a frase fechou ("fim")."""
    from vosk import KaldiRecognizer

    r = KaldiRecognizer(modelo, TAXA)
    r.SetWords(True)
    r.AcceptWaveform(bytes(TAXA))  # os 0,5 s de silêncio de partida do robô
    dados, passos, apareceu = pcm(som), [], False
    for p in range(0, len(dados), BLOCO * 2):
        agora = (p / 2 + BLOCO) / TAXA
        if r.AcceptWaveform(dados[p : p + BLOCO * 2]):
            r.Result()
            apareceu = False
            passos.append((agora, "fim"))
        elif not apareceu and "atlas" in json.loads(r.PartialResult())["partial"].split():
            apareceu = True
            passos.append((agora, "nome"))
    return passos


def conferir(montador, extratores: Path, pesos: Path, linha: dict) -> dict:
    """As viradas da face com o Vosk sozinho e com o detector junto."""
    nomeSom.PESOS = pesos
    chave = linha["chave"]
    som, fim = montador(chave)
    calado = 0.0 if chave[0] == "fleurs" else CALADO_S
    dados = pcm(np.concatenate([np.zeros(int(calado * TAXA), np.float32), som]))
    passos = [(t + calado, o) for t, o in linha["passos"]]
    parcial = ""
    detector = NomeConferido(NomeNoParcial(lambda: parcial, "atlas"), SomDoNome(extratores))
    assert detector.som is not None
    # As contas de 80 ms começam em qualquer ponto da fala, como no robô.
    detector.som.notas(bytes(2 * (semente(*chave, "fase") % PASSO)))
    viradas = []
    virou = False  # o segundo aviso da mesma frase não vira a face de novo
    for p in range(0, len(dados), BLOCO * 2):
        agora = (p / 2 + BLOCO) / TAXA
        while passos and passos[0][0] <= agora + 1e-6:
            parcial = "atlas" if passos.pop(0)[1] == "nome" else ""
            if not parcial:
                detector.recomecar()
                virou = False
        if detector.ouvir(dados[p : p + BLOCO * 2]) and not virou:
            viradas.append(agora)
            virou = True
    assert detector.som is not None, "o detector falhou no meio"
    vosk = [t + calado for t, o in linha["passos"] if o == "nome"]
    return dict(chave=chave, fim=fim + calado, s=len(som) / TAXA, vosk=vosk, juntos=viradas)


def mostrar(prova: list[dict]) -> None:
    alheia = [r for r in prova if r["chave"][0] == "fleurs"]
    if alheia:
        horas = sum(r["s"] for r in alheia) / 3600
        contas = {q: sum(len(r[q]) for r in alheia) for q in ("vosk", "juntos")}
        print(f"FLEURS, {horas:.2f} h: " + ", ".join(f"{q} {n}" for q, n in contas.items()))
    print(f"{'cena':15}{'pega: vosk':>11}{'juntos':>8}{'à toa: vosk':>13}{'juntos':>8}")
    for cena in CENAS:
        da = [r for r in prova if r["chave"][0] == cena]
        grupo = {t: [r for r in da if FRASES[r["chave"][2]][0] == t] for t in ("sim", "nao")}
        taxas = [
            100 * np.mean([bool(r[q]) for r in grupo[t]])
            for t in ("sim", "nao")
            for q in ("vosk", "juntos")
        ]
        print("{:15}{:10.0f}%{:7.0f}%{:12.0f}%{:7.0f}%".format(cena, *taxas))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--pasta", type=Path, required=True)
    p.add_argument("--vosk", type=Path, required=True)
    p.add_argument("--ruido", type=Path, required=True, help="dos insumos da release")
    p.add_argument("--fleurs", type=Path, help="pasta com os wavs de 16 kHz")
    p.add_argument("--extratores", type=Path, default=EXTRATORES)
    p.add_argument("--pesos", type=Path, default=nomeSom.PESOS, help="outra rede, a comparar")
    p.add_argument("--processos", type=int, default=6)
    a = p.parse_args()

    vozes = sorted(v.name for v in (a.pasta / "banco").iterdir() if v.name not in TREINO)
    chaves: list[list] = [[c, v, n] for c in CENAS for v in vozes for n in range(len(FRASES))]
    if a.fleurs:
        wavs = sorted(w.name for w in a.fleurs.glob("*.wav"))
        chaves += [["fleurs", *wavs[i : i + 10]] for i in range(0, len(wavs), 10)]
    montador = partial(montarSom, a.pasta, ler(a.ruido), a.fleurs)

    guardado = a.pasta / "vosk-nome.jsonl"
    linhas = [json.loads(x) for x in guardado.open()] if guardado.exists() else []
    feitas = {tuple(x["chave"]) for x in linhas}
    faltam = [c for c in chaves if tuple(c) not in feitas]
    if faltam:
        from vosk import Model, SetLogLevel

        SetLogLevel(-1)
        modelo = Model(str(a.vosk))

        def um(chave: list) -> dict:
            return dict(chave=chave, passos=ouvirComVosk(modelo, montador(chave)[0]))

        with guardado.open("a") as f, ThreadPoolExecutor(a.processos) as pool:
            for linha in pool.map(um, faltam):
                f.write(json.dumps(linha) + "\n")
                f.flush()
                linhas.append(linha)

    pedidas = {tuple(c) for c in chaves}
    linhas = [x for x in linhas if tuple(x["chave"]) in pedidas]
    with ProcessPoolExecutor(a.processos) as pool:
        confere = partial(conferir, montador, a.extratores, a.pesos)
        prova = list(pool.map(confere, linhas, chunksize=10))
    mostrar(prova)


if __name__ == "__main__":
    main()
