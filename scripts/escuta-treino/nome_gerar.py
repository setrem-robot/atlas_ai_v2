#!/usr/bin/env python3
"""Sintetiza as vozes do detector do nome: o banco de teste e os clipes de treino.

Treino: Kokoro (Apache-2.0), vozes misturadas duas a duas, e `cadu`/`faber` do
Piper (CC0). Ficam fora dele, só para o teste: as três vozes brasileiras do
Kokoro, `jeff`, `dii`, as do Edge e as frases de `frases-nome.tsv`.

Do Kokoro (github.com/thewh1teagle/kokoro-onnx, release model-files-v1.0):
  kokoro-v1.0.onnx  sha256 7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5
  voices-v1.0.bin

Retomável: clipe que já existe não é refeito. No PC, ~0,7 s por clipe.

Uso:  python nome_gerar.py --pasta DIR --vozes DIR_PIPER --kokoro DIR_KOKORO [--quantos 3000]
      (3000 com o nome e o dobro sem; precisa de rede para as vozes do Edge)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import wave
from pathlib import Path

import numpy as np
from nome_cenas import AQUI, TAXA

FORA = ("pf_dora", "pm_alex", "pm_santa")
ANTES = ["", "", "", "", "Ei, ", "Oi, ", "Ô ", "Olá, ", "Bom dia, ", "Boa tarde, ", "Então, "]
ANTES += ["E aí, ", "Escuta, ", "Obrigado, ", "Tá bom, ", "Fala, ", "Agora, "]


def textos() -> tuple[list[str], list[str]]:
    """Frases soltas do treino do LLM, sem o nome, e as palavras parecidas com ele."""
    import sys

    sys.path.insert(0, str(AQUI.parent / "treino"))
    import dataset
    from gerar_audio import lerFrases

    banco = {t for _, t in lerFrases(AQUI / "frases-nome.tsv")}
    frases: set[str] = set()
    for exemplo in dataset.gerar():
        for m in exemplo["messages"]:
            if m["role"] != "system":
                frases |= {s.strip() for s in re.split(r"(?<=[.!?])\s+", m["content"])}
    boas = sorted(
        s
        for s in frases
        if 8 < len(s) < 90
        and "atlas" not in s.lower()
        and s not in banco
        and not re.search(r"[\d*_#\[\]{}<>/|]", s)
    )
    random.Random(1).shuffle(boas)
    parecidas = (AQUI / "palavras-parecidas.txt").read_text(encoding="utf-8").splitlines()
    return boas[:9000], [p for p in parecidas if p not in banco]


def escolher(tipo: str, frases: list[str], parecidas: list[str], r: random.Random) -> str:
    if tipo == "pos":
        fim = r.choice(["!", "?", ".", ", ", ", ", ", ", " "])
        resto = frases[r.randrange(len(frases))] if fim[-1] == " " else ""
        return r.choice(ANTES) + "Atlas" + fim + (resto[0].lower() + resto[1:] if resto else "")
    return r.choice(parecidas) if r.random() < 0.4 else frases[r.randrange(len(frases))]


def salvar(destino: Path, som: np.ndarray, taxa: int) -> None:
    from scipy.signal import resample_poly

    som = som.astype(np.float32)
    if taxa != TAXA:
        som = resample_poly(som, TAXA, taxa)
    som = som / (np.abs(som).max() + 1e-9) * 0.7
    tmp = destino.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TAXA)
        w.writeframes((som * 32767).astype(np.int16).tobytes())
    tmp.rename(destino)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--pasta", type=Path, required=True)
    p.add_argument("--vozes", type=Path, required=True, help="os .onnx do Piper")
    p.add_argument("--kokoro", type=Path, required=True)
    p.add_argument("--quantos", type=int, default=3000)
    a = p.parse_args()

    from gerar_audio import gerarEdge, gerarPiper, lerFrases
    from kokoro_onnx import Kokoro
    from piper import PiperVoice, SynthesisConfig

    banco = lerFrases(AQUI / "frases-nome.tsv")
    gerarPiper(banco, a.vozes, a.pasta / "banco")
    asyncio.run(gerarEdge(banco, a.pasta / "banco"))
    kokoro = Kokoro(str(a.kokoro / "kokoro-v1.0.onnx"), str(a.kokoro / "voices-v1.0.bin"))
    for voz in FORA:
        (a.pasta / "banco" / voz).mkdir(parents=True, exist_ok=True)
        for i, (_, texto) in enumerate(banco):
            destino = a.pasta / "banco" / voz / f"{i:03d}.wav"
            if not destino.exists():
                salvar(destino, *kokoro.create(texto, voice=voz, speed=1.0, lang="pt-br"))

    treino = a.pasta / "treino"
    treino.mkdir(exist_ok=True)
    arquivo = treino / "textos.json"
    if not arquivo.exists():
        arquivo.write_text(json.dumps(textos(), ensure_ascii=False), encoding="utf-8")
    frases, parecidas = json.loads(arquivo.read_text(encoding="utf-8"))
    vozes = [v for v in sorted(kokoro.get_voices()) if v not in FORA]
    piper = [PiperVoice.load(str(a.vozes / f"pt_BR-{n}-medium.onnx")) for n in ("cadu", "faber")]
    with (treino / "meta.jsonl").open("a", encoding="utf-8") as meta:
        for tipo, n in ((t, n) for n in range(a.quantos * 2) for t in ("pos", "neg")):
            destino = treino / tipo / f"{n:05d}.wav"
            if destino.exists() or (tipo == "pos" and n >= a.quantos):
                continue
            destino.parent.mkdir(exist_ok=True)
            r = random.Random(f"{tipo}{n}")
            texto = escolher(tipo, frases, parecidas, r)
            if r.random() < 0.15:
                voz = r.choice(piper)
                jeito = SynthesisConfig(
                    length_scale=r.uniform(0.75, 1.35),
                    noise_scale=r.uniform(0.4, 1.0),
                    noise_w_scale=r.uniform(0.4, 1.1),
                )
                som = np.concatenate([x.audio_float_array for x in voz.synthesize(texto, jeito)])
                taxa = voz.config.sample_rate
            else:
                uma, outra = r.sample(vozes, 2)
                m = r.random()
                mistura = kokoro.get_voice_style(uma) * m + kokoro.get_voice_style(outra) * (1 - m)
                som, taxa = kokoro.create(
                    texto, voice=mistura, speed=r.uniform(0.75, 1.3), lang="pt-br"
                )
            salvar(destino, som, taxa)
            meta.write(json.dumps([tipo, n, texto], ensure_ascii=False) + "\n")
            meta.flush()


if __name__ == "__main__":
    main()
