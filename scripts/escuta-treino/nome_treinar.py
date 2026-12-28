#!/usr/bin/env python3
"""Treina a rede do detector do nome com os clipes de `nome_gerar.py`.

1. acha onde o nome termina em cada clipe (o Vosk alinha quando há fala depois);
2. põe cada clipe em quatro cenas sorteadas (sala, ruído, zumbido e gente falando
   junto, tudo sintético: o ruído do Pi fica para o teste) e extrai os traços;
3. treina uma rede de 134 mil pesos, insistindo no que ela mais erra.

Retomável até o passo 3, que leva um minuto na placa de vídeo. Precisa de torch.

Uso:  python nome_treinar.py --pasta DIR --vosk DIR_VOSK_PT_ATLAS --saida nome-atlas.npz
Troque o arquivo de `src/roboteye/hearing/`, e o hash em TREINO-E-OTIMIZACAO.md, só
depois de `nome_provar.py`.
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from nome_cenas import EXTRATORES, TAXA, Extrator, comVoz, filtrar, ler, pcm, quando, rms, sala
from nome_cenas import semente as sementeDe

from roboteye.hearing.nomeSom import JANELA

VARIACOES = 4
LOTE = 100
PASSOS = 12000


def fala(treino: Path, tipo: str, n: int) -> np.ndarray:
    y = ler(treino / tipo / f"{n:05d}.wav")
    a, b = comVoz(y)
    return y[a : b + 1]


def alinhar(treino: Path, textos: dict, modeloVosk: Path) -> dict[int, float | None]:
    """Em que segundo o nome termina em cada clipe; None se o Vosk não o achou."""
    arquivo = treino / "fim.json"
    if arquivo.exists():
        return {int(n): v for n, v in json.loads(arquivo.read_text()).items()}
    from vosk import KaldiRecognizer, Model, SetLogLevel

    SetLogLevel(-1)
    modelo = Model(str(modeloVosk))

    def um(n: int) -> tuple[int, float | None]:
        y = fala(treino, "pos", n)
        if textos["pos", n].rstrip("!?., ").endswith("Atlas"):
            return n, len(y) / TAXA
        r = KaldiRecognizer(modelo, TAXA)
        r.SetWords(True)
        r.AcceptWaveform(pcm(np.concatenate([np.zeros(TAXA), y, np.zeros(TAXA // 2)])))
        palavras = json.loads(r.FinalResult()).get("result", [])
        return n, next((p["end"] - 1 for p in palavras if p["word"] == "atlas"), None)

    with ThreadPoolExecutor(6) as p:
        fim = dict(p.map(um, [n for t, n in textos if t == "pos"]))
    arquivo.write_text(json.dumps(fim))
    return fim


def chiado(rng, n: int) -> np.ndarray:
    f = np.maximum(np.fft.rfftfreq(n, 1 / TAXA), 40)
    return np.fft.irfft(np.fft.rfft(rng.standard_normal(n)) * f ** -rng.uniform(0, 1), n)


def cena(treino: Path, tipo: str, n: int, k: int, alheias: int) -> tuple[np.ndarray, float]:
    """O clipe numa situação sorteada, e em que segundo ele começa."""
    rng = np.random.default_rng(sementeDe("treino", tipo, n, k))
    y = fala(treino, tipo, n)
    antes = np.zeros(int(rng.uniform(1.3, 2.2) * TAXA), np.float32)
    depois = np.zeros(int(rng.uniform(0.6, 1.2) * TAXA), np.float32)
    if rng.random() < 0.3:
        outra = fala(treino, "neg", int(rng.integers(alheias))) * rng.uniform(0.4, 1.2)
        antes = np.concatenate([antes, outra, np.zeros(int(rng.uniform(0.1, 0.6) * TAXA))])
    x = np.concatenate([antes, y, depois]).astype(np.float32)
    total, a, b = len(x), len(antes), len(antes) + len(y)
    nivel = 10 ** (rng.uniform(-45, -18) / 20)
    if rng.random() < 0.55:
        x = sala(x, rng, rng.uniform(0.15, 0.9), rng.uniform(0.2, 0.9))[:total]
    x = x * (nivel / rms(x[a:b]))
    snr = rng.uniform(-2, 30)
    ruido = chiado(rng, total)
    if rng.random() < 0.25:
        outra = np.concatenate([fala(treino, "neg", int(rng.integers(alheias))), np.zeros(3000)])
        outra = np.tile(outra, 1 + total // len(outra))[:total]
        ruido = 0.5 * ruido / rms(ruido) + outra / rms(outra)
        snr = max(snr, 5)
    x = x + ruido * (rms(filtrar(x[a:b])) / rms(filtrar(ruido)) / 10 ** (snr / 20))
    if rng.random() < 0.3:
        t = 2 * np.pi * np.arange(total) / TAXA
        rede = np.sin(60 * t + rng.random() * 6) + 0.5 * np.sin(120 * t + rng.random() * 6)
        x = x + 10 ** (rng.uniform(-30, -6) / 20) * rede
    return filtrar(np.clip(x, -1, 1)), a / TAXA


def extrair(pasta: Path, textos: dict, fim: dict, extrator: Extrator) -> None:
    """tracos/<tipo>-<variação>-<lote>.npz: X, e y = 1 nome terminou, 0 não, -1 ignore."""
    treino, tracos = pasta / "treino", pasta / "tracos"
    tracos.mkdir(exist_ok=True)
    alheias = min(sum(t == "neg" for t, _ in textos), 500)

    def lote(tarefa) -> None:
        tipo, k, ns = tarefa
        destino = tracos / f"{tipo}-{k}-{ns[0]:05d}.npz"
        if destino.exists():
            return
        X, Y, tamanhos = [], [], []
        for n in ns:
            if tipo == "pos" and fim.get(n) is None:
                continue
            som, comeco = cena(treino, tipo, n, k, alheias)
            z = extrator.tudo(som)
            q = quando(np.arange(len(z)))
            y = np.zeros(len(z), np.int8)
            if tipo == "pos":
                f = comeco + fim[n]
                y[(q > f - 0.35) & (q < f + 0.6)] = -1
                y[(q >= f - 0.02) & (q <= f + 0.3)] = 1
            X.append(z.astype(np.float16))
            Y.append(y)
            tamanhos.append(len(z))
        tmp = destino.with_suffix(".tmp.npz")
        np.savez(tmp, X=np.concatenate(X), y=np.concatenate(Y), tamanhos=tamanhos)
        tmp.rename(destino)

    tarefas = []
    for tipo in ("pos", "neg"):
        ns = sorted(n for t, n in textos if t == tipo)
        partes = [ns[i : i + LOTE] for i in range(0, len(ns), LOTE)]
        tarefas += [(tipo, k, parte) for k in range(VARIACOES) for parte in partes]
    with ThreadPoolExecutor(8) as p:
        list(p.map(lote, tarefas))


def carregar(tracos: Path) -> dict[bool, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """validação? -> (traços, fim de cada janela, resposta). Valida nos últimos 10% dos clipes."""
    arquivos = sorted(tracos.glob("*-*-?????.npz"))
    lotes = {t: sorted({a.stem[-5:] for a in arquivos if a.stem[:3] == t}) for t in ("pos", "neg")}
    separados = {t: set(ls[-max(1, len(ls) // 10) :]) for t, ls in lotes.items()}
    partes = {v: ([], [], []) for v in (False, True)}
    linhas = {False: 0, True: 0}
    for arquivo in arquivos:
        validar = arquivo.stem[-5:] in separados[arquivo.stem[:3]]
        X, fins, Y = partes[validar]
        d = np.load(arquivo)
        y, comeco = d["y"], 0
        for tamanho in d["tamanhos"]:
            i = np.arange(comeco + JANELA - 1, comeco + tamanho)
            i = i[y[i] >= 0]
            fins.append(i + linhas[validar])
            Y.append(y[i])
            comeco += tamanho
        X.append(d["X"])
        linhas[validar] += len(y)
    return {v: tuple(map(np.concatenate, p)) for v, p in partes.items()}


def treinar(tracos: Path, saida: Path) -> None:
    import torch
    from torch import nn

    torch.manual_seed(0)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    dados = {v: [torch.tensor(x).to(dev) for x in p] for v, p in carregar(tracos).items()}
    X, _, Y = dados[False]
    media, desvio = X.float().mean(0), X.float().std(0)
    volta = torch.arange(-JANELA + 1, 1, device=dev)

    def janelas(validar: bool, i):
        x, fins, _ = dados[validar]
        return (x[fins[i][:, None] + volta].float() - media) / desvio

    rede = nn.Sequential(
        nn.Flatten(),
        nn.Linear(JANELA * 96, 96),
        nn.ReLU(),
        nn.Dropout(0.3),
        nn.Linear(96, 48),
        nn.ReLU(),
        nn.Dropout(0.2),
        nn.Linear(48, 1),
    ).to(dev)

    def notas(validar: bool, i):
        rede.eval()
        with torch.no_grad():
            q = torch.cat([rede(janelas(validar, p))[:, 0] for p in i.split(8192)])
        rede.train()
        return q

    sim, nao = torch.nonzero(Y == 1)[:, 0], torch.nonzero(Y == 0)[:, 0]
    dificeis = nao[:0]
    opt = torch.optim.AdamW(rede.parameters(), 1e-3, weight_decay=1e-2)
    ritmo = torch.optim.lr_scheduler.OneCycleLR(opt, 2e-3, PASSOS)
    for k in range(PASSOS):
        if k and k % 1500 == 0:
            dificeis = nao[notas(False, nao).topk(len(nao) // 50).indices]
        sorteio = [(sim, 512), (nao, 1536), (dificeis, 1024)]
        i = torch.cat([g[torch.randint(len(g), (n,), device=dev)] for g, n in sorteio if len(g)])
        saiu = rede(janelas(False, i) + 0.05 * torch.randn(1, device=dev))[:, 0]
        perda = nn.functional.binary_cross_entropy_with_logits(saiu, Y[i].float())
        opt.zero_grad()
        perda.backward()
        opt.step()
        ritmo.step()
        if k % 1500 == 1499:
            certo = dados[True][2]
            q = notas(True, torch.arange(len(certo), device=dev))
            erradas = q[certo == 0]
            limiar = erradas.topk(max(1, int(len(erradas) * 0.08 / 3600 * 10))).values[-1]
            pego = (q[certo == 1] > limiar).float().mean()
            print(f"{k + 1}: perda {perda:.4f}, pega {pego:.1%} com 10 erros por hora", flush=True)

    pesos = {f"w{i}": w.detach().cpu().numpy() for i, w in enumerate(rede.parameters())}
    np.savez_compressed(
        saida,
        m=media.cpu().numpy(),
        s=desvio.cpu().numpy(),
        **{nome: w.astype(np.float16) for nome, w in pesos.items()},
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--pasta", type=Path, required=True)
    p.add_argument("--vosk", type=Path, required=True, help="o vosk-pt-atlas, para alinhar")
    p.add_argument("--extratores", type=Path, default=EXTRATORES)
    p.add_argument("--saida", type=Path, required=True)
    a = p.parse_args()

    linhas = (a.pasta / "treino/meta.jsonl").read_text(encoding="utf-8").splitlines()
    textos = {(t, n): s for t, n, s, *_ in map(json.loads, linhas)}
    fim = alinhar(a.pasta / "treino", textos, a.vosk)
    print(f"nome não achado em {sum(v is None for v in fim.values())} de {len(fim)}", flush=True)
    extrair(a.pasta, textos, fim, Extrator(a.extratores))
    treinar(a.pasta / "tracos", a.saida)


if __name__ == "__main__":
    main()
