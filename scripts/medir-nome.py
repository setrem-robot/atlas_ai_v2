#!/usr/bin/env python3
"""Mede no Pi, em ~1 min, o que o detector do nome gasta: CPU, RAM e atraso.

**Isto é só o detector.** No robô ele roda no fio que alimenta o Vosk, e as duas
contas se somam: resultado bom aqui não garante folga. Antes de deixar ligado,
meça também o robô inteiro, com `scripts/medir-pi.sh` e perguntas de verdade.

Não abre o microfone nem mexe no robô: passa 25 s de ruído pelo detector no ritmo
do microfone (30 ms por bloco), duas vezes. Na segunda, pergunte algo à Atlas, para
ver a conta com ela respondendo.

Antes:  ./scripts/baixar-modelo-escuta.sh --nome
Uso:    .venv/bin/python scripts/medir-nome.py [PASTA_DO_MODELO]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from roboteye.hearing.nomeSom import SomDoNome  # noqa: E402

BLOCO_S = 0.03
SEGUNDOS = 25


def ram() -> float:
    linhas = Path("/proc/self/status").read_text().splitlines()
    return next(int(x.split()[1]) for x in linhas if x.startswith("VmRSS")) / 1024


def medir(som: SomDoNome, blocos: list[bytes]) -> None:
    contas = []
    cpu, comeco = time.process_time(), time.perf_counter()
    for n, bloco in enumerate(blocos):
        time.sleep(max(0.0, comeco + n * BLOCO_S - time.perf_counter()))
        antes = time.perf_counter()
        if som.notas(bloco):
            contas.append((time.perf_counter() - antes) * 1000)
    total = time.perf_counter() - comeco
    print(f"  CPU: {(time.process_time() - cpu) / total * 100:.1f}% de um núcleo")
    p50, p95 = np.percentile(contas, [50, 95])
    print(f"  conta por nota (uma a cada 80 ms): {p50:.1f} ms; 95%: {p95:.1f} ms", end="")
    print(f"; pior: {max(contas):.1f} ms")
    print(f"  atrasada no fim: {max(0.0, total - len(blocos) * BLOCO_S) * 1000:.0f} ms")


def main() -> None:
    pasta = Path(sys.argv[1]) if len(sys.argv) > 1 else RAIZ / "models/escuta/nome"
    antes = ram()
    som = SomDoNome(pasta)
    ruido = np.random.default_rng(0).normal(0, 300, int(SEGUNDOS / BLOCO_S) * 480)
    blocos = [b.tobytes() for b in ruido.astype(np.int16).reshape(-1, 480)]
    for bloco in blocos[:100]:
        som.notas(bloco)
    print(f"RAM do detector: {ram() - antes:.0f} MiB")
    print(f"1) robô parado ({SEGUNDOS} s)")
    medir(som, blocos)
    input("2) faça uma pergunta comprida à Atlas e aperte Enter assim que ela começar: ")
    medir(som, blocos)
    print("95% acima de 30 ms, ou atraso crescendo: não ligue.")
    print("Abaixo disso ainda não garante folga: falta somar o Vosk, que roda no mesmo fio.")
    print("Antes de deixar ligado, meça o robô inteiro (scripts/medir-pi.sh) com e sem ele.")


if __name__ == "__main__":
    main()
