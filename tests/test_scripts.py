"""Os scripts usam o roboteye de fora, e ninguém os abre quando o código muda.

Dois quebraram assim: o filtro do microfone trocou de nome, e eles só avisariam
na hora de alguém precisar.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
#: Pelo texto, e não por `ast`: assim vale também para o Python dentro de um .sh.
IMPORTA = re.compile(
    r"(?:from +roboteye[\w.]* +import +(?:\([^)]*\)|\w+(?: +as +\w+)?(?: *, *\w+(?: +as +\w+)?)*)"
    r"|import +roboteye[\w.]*)"
)


def importacoes() -> list:
    achados = []
    for arquivo in sorted(SCRIPTS.rglob("*")):
        if arquivo.suffix not in {".py", ".sh", ".ps1"}:
            continue
        texto = arquivo.read_text(encoding="utf-8")
        for m in IMPORTA.finditer(texto):
            numero = texto.count("\n", 0, m.start()) + 1
            onde = f"{arquivo.relative_to(SCRIPTS).as_posix()}:{numero}"
            achados.append(pytest.param(m.group(), id=onde))
    return achados


@pytest.mark.parametrize("linha", importacoes())
def testOQueOScriptImportaExiste(linha: str) -> None:
    exec(linha, {})


def testAcheiAsImportacoesNosDoisTiposDeArquivo() -> None:
    achados = " ".join(p.id for p in importacoes())
    assert "testar-microfone.sh" in achados
    assert "escuta-treino/avaliar.py" in achados


def veredito(tmp_path: Path, som: np.ndarray) -> str:
    """Roda o Python do testar-microfone.sh com um microfone falso."""
    np.save(tmp_path / "som.npy", som.astype(np.float32)[:, None])
    (tmp_path / "sounddevice.py").write_text(
        "import numpy as np\n"
        f"def rec(*a, **k): return np.load({str(tmp_path / 'som.npy')!r})\n"
        "def wait(): pass\n",
        encoding="utf-8",
    )
    texto = (SCRIPTS / "testar-microfone.sh").read_text(encoding="utf-8")
    programa = tmp_path / "programa.py"
    programa.write_text(texto.split("<<'PY'\n")[1].split("\nPY\n")[0], encoding="utf-8")
    pronto = subprocess.run(
        [sys.executable, str(programa), "10", str(SCRIPTS.parent)],
        capture_output=True,
        encoding="utf-8",
        env={"PYTHONIOENCODING": "utf-8"},
        timeout=60,
    )
    assert pronto.returncode == 0, pronto.stderr
    return pronto.stdout


@pytest.mark.parametrize(
    ("vozDb", "esperado"),
    [(None, "NAO ESTA CAPTANDO"), (-52, "FRACO"), (-35, "MICROFONE OK")],
)
def testOVereditoDoMicrofone(tmp_path: Path, vozDb: float | None, esperado: str) -> None:
    t = np.arange(10 * 16000) / 16000
    # O zumbido do robô, começando no pico: é aí que o filtro mais estranha.
    som = 0.38 * np.cos(2 * np.pi * 60 * t) + 0.2 * np.cos(2 * np.pi * 120 * t)
    som += np.random.default_rng(1).normal(0, 10 ** (-62 / 20), len(t))
    if vozDb is not None:
        # Fala sem parar: quatro sílabas por segundo, todos os segundos iguais.
        silabas = np.sin(2 * np.pi * 4 * t) > 0
        som += silabas * 10 ** (vozDb / 20) * np.sqrt(2) * np.sin(2 * np.pi * 600 * t)
    assert esperado in veredito(tmp_path, som)
