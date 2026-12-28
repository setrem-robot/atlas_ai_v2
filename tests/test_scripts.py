"""Os scripts usam o roboteye de fora, e ninguém os abre quando o código muda.

Dois quebraram assim: o filtro do microfone trocou de nome, e eles só avisariam
na hora de alguém precisar.
"""

from __future__ import annotations

import os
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


#: Um microfone falso que, como a placa do robô, só grava a 48 kHz.
SOUNDDEVICE = """
import os
from pathlib import Path
import numpy as np
SOM = Path(__file__).with_name("som.npy")
def query_devices(device=None, kind=None):
    if not SOM.exists():
        raise ValueError(f"No input device matching {device!r}")
    return {"name": "Placa USB"} if kind else []
class InputStream:
    def __init__(self, samplerate, device, **k):
        if samplerate != 48000 or device != 3 or "OCUPADA" in os.environ:
            raise ValueError(f"Device unavailable {device!r}")
    def __enter__(self): return self
    def __exit__(self, *a): pass
def rec(quadros, samplerate, channels, dtype, device):
    som = np.repeat(np.load(SOM), 3)
    assert (quadros, samplerate, device) == (len(som), 48000, 3)
    return som[:, None]
def wait(): pass
"""


def rodar(tmp_path: Path, som: np.ndarray | None, **ambiente: str) -> tuple[int, str]:
    """Roda o Python do testar-microfone.sh com o microfone falso."""
    if som is not None:
        np.save(tmp_path / "som.npy", som.astype(np.float32))
    (tmp_path / "sounddevice.py").write_text(SOUNDDEVICE, encoding="utf-8")
    texto = (SCRIPTS / "testar-microfone.sh").read_text(encoding="utf-8")
    programa = tmp_path / "programa.py"
    programa.write_text(
        # O /proc/asound de mentira: se há placa não pode depender deste computador.
        f"import sys\nsys.path.insert(0, {str(SCRIPTS.parent / 'src')!r})\n"
        "from pathlib import Path\nfrom roboteye.hearing import ganho\n"
        f"ganho.ASOUND = Path({str(tmp_path / 'asound')!r})\n"
        + texto.split("<<'PY'\n")[1].split("\nPY\n")[0],
        encoding="utf-8",
    )
    # O Windows não abre o Python sem SYSTEMROOT e USERPROFILE.
    herdado = {k: v for k, v in os.environ.items() if not k.startswith("ROBOTEYE_")}
    pronto = subprocess.run(
        [sys.executable, str(programa), "10", str(SCRIPTS.parent)],
        capture_output=True,
        encoding="utf-8",
        env={**herdado, "PYTHONIOENCODING": "utf-8", "ROBOTEYE_HEARING_DEVICE": "3", **ambiente},
        timeout=60,
    )
    assert pronto.stderr == ""
    return pronto.returncode, pronto.stdout


def somDoRobo(vozDb: float | None) -> np.ndarray:
    t = np.arange(10 * 16000) / 16000
    # O zumbido do robô, começando no pico: é aí que o filtro mais estranha.
    som = 0.38 * np.cos(2 * np.pi * 60 * t) + 0.2 * np.cos(2 * np.pi * 120 * t)
    som += np.random.default_rng(1).normal(0, 10 ** (-62 / 20), len(t))
    if vozDb is not None:
        # Fala sem parar: quatro sílabas por segundo, todos os segundos iguais.
        silabas = np.sin(2 * np.pi * 4 * t) > 0
        som += silabas * 10 ** (vozDb / 20) * np.sqrt(2) * np.sin(2 * np.pi * 600 * t)
    return np.clip(som, -1.0, 0.94)  # a placa do robô corta torto


@pytest.mark.parametrize(
    ("vozDb", "esperado"),
    [
        (None, "NAO ESTA CAPTANDO"),
        (-52, "FRACO"),
        (-35, "MICROFONE OK"),
        (-6, "ESTOURANDO"),
    ],
)
def testOVereditoDoMicrofone(tmp_path: Path, vozDb: float | None, esperado: str) -> None:
    codigo, tela = rodar(tmp_path, somDoRobo(vozDb))
    assert codigo == 0
    assert esperado in tela
    assert "Placa USB (48000 Hz)" in tela


def comZerosNoComeco(segundos: int, vozDb: float | None = None) -> np.ndarray:
    som = somDoRobo(vozDb)
    som[: segundos * 16000] = 0
    return som


def bitsSoltos(passo: int) -> np.ndarray:
    som = np.zeros(10 * 16000)
    som[5000::passo] = 1 / 32768
    return som


@pytest.mark.parametrize(
    "som",
    [
        comZerosNoComeco(1),
        comZerosNoComeco(2),
        bitsSoltos(200000),
        bitsSoltos(2500),
        np.zeros(10 * 16000),
    ],
    ids=["1 s de zeros", "2 s de zeros", "um bit solto", "bits soltos", "so zeros"],
)
def testZerosNaoViramVoz(tmp_path: Path, som: np.ndarray) -> None:
    assert "NAO ESTA CAPTANDO" in rodar(tmp_path, som)[1]


def testVozDepoisDosZerosContinuaValendo(tmp_path: Path) -> None:
    assert "MICROFONE OK" in rodar(tmp_path, comZerosNoComeco(2, vozDb=-35))[1]


def testEstourandoNaoMandaMexerNoGanhoAMao(tmp_path: Path) -> None:
    # O configurar-audio.sh põe um ganho fixo, que pode ser maior que o do robô.
    _, tela = rodar(tmp_path, somDoRobo(-6))
    assert "ele baixa o ganho sozinho" in tela
    assert "configurar-audio" not in tela


def testPlacaOcupadaDizParaPararORobo(tmp_path: Path) -> None:
    (tmp_path / "asound" / "card3" / "pcm0c").mkdir(parents=True)
    codigo, tela = rodar(tmp_path, somDoRobo(None), OCUPADA="1")
    assert codigo == 1
    assert "systemctl stop roboteye" in tela


def testSemMicrofoneDizParaLigarUm(tmp_path: Path) -> None:
    codigo, tela = rodar(tmp_path, None)
    assert codigo == 1
    assert "NENHUM MICROFONE" in tela


def testOQueEstaNoEnvNaoVaiParaATela(tmp_path: Path) -> None:
    _, tela = rodar(tmp_path, None, ROBOTEYE_HEARING_DEVICE="segredo")
    assert "segredo" not in tela
    _, tela = rodar(tmp_path, None, ROBOTEYE_HEARING_BACKEND="segredo")
    assert "O .env tem um valor" in tela
    assert "segredo" not in tela
