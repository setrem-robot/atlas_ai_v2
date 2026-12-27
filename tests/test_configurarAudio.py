"""O script que aponta o som do sistema, com placas de mentira.

`aplay`, `arecord` e `amixer` viram scripts que devolvem o que o ALSA diria: o
que se confere é qual placa o script escolheu, não se ela toca.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="script do robô, só Linux")

SCRIPT = Path(__file__).parent.parent / "scripts" / "configurar-audio.sh"

HDMI = "card {n}: vc4hdmi0 [vc4-hdmi-0], device 0: MAI PCM i2s-hifi-0"
DONGLE = "card {n}: Device [USB Audio Device], device 0: USB Audio [USB Audio]"
MICROFONE = "card {n}: Mic [Samson USB Microphone], device 0: USB Audio [USB Audio]"


class Som:
    def __init__(self, pasta: Path) -> None:
        self.pasta = pasta
        self.conf = pasta / "asound.conf"
        self.chamadas = pasta / "amixer.log"
        self.chamadas.touch()
        (pasta / "bin").mkdir()
        (pasta / "proc").mkdir()
        self.comando("amixer", f'echo "$*" >> {self.chamadas}')
        self.comando("alsactl", "exit 0")

    def comando(self, nome: str, corpo: str) -> None:
        arquivo = self.pasta / "bin" / nome
        arquivo.write_text(f"#!/bin/bash\n{corpo}\n")
        arquivo.chmod(0o755)

    def placas(self, *, tocam: dict[int, str], gravam: dict[int, str]) -> None:
        for nome, placas in (("aplay", tocam), ("arecord", gravam)):
            linhas = "\n".join(linha.format(n=n) for n, linha in placas.items())
            self.comando(nome, f"cat <<'FIM'\n{linhas}\nFIM")
        nomes = {n: linha.split()[2] for n, linha in {**tocam, **gravam}.items()}
        (self.pasta / "proc/cards").write_text(
            "".join(f" {n} [{nome:<15}]: driver - nome\n" for n, nome in nomes.items())
        )

    def rodar(self, *args: str) -> str:
        return subprocess.run(
            [str(SCRIPT), *args],
            env={
                **os.environ,
                "PATH": f"{self.pasta / 'bin'}:{os.environ['PATH']}",
                "ROBOTEYE_ASOUND_CONF": str(self.conf),
                "ROBOTEYE_PROC_ASOUND": str(self.pasta / "proc"),
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout

    @property
    def alvos(self) -> list[str]:
        """A placa da saída e a do microfone, nessa ordem."""
        return re.findall(r'pcm "(hw:[^"]+)"', self.conf.read_text())


@pytest.fixture
def som(tmp_path: Path) -> Som:
    return Som(tmp_path)


def testDongleUnicoTocaEGrava(som: Som) -> None:
    som.placas(tocam={0: HDMI, 2: DONGLE}, gravam={2: DONGLE})
    som.rodar()
    assert som.alvos == ["hw:CARD=Device,DEV=0"] * 2


def testMicrofoneSeparadoDaCaixa(som: Som) -> None:
    """C-26: o microfone era procurado na placa da caixa, que não grava."""
    som.placas(tocam={0: HDMI, 2: DONGLE}, gravam={3: MICROFONE})
    som.rodar()
    assert som.alvos == ["hw:CARD=Device,DEV=0", "hw:CARD=Mic,DEV=0"]
    chamadas = som.chamadas.read_text()
    assert "-c 3 sset Mic 80% cap" in chamadas
    assert "-c 2 sset Speaker 85% unmute" in chamadas


def testSomPeloHdmiComMicrofoneUsb(som: Som) -> None:
    som.placas(tocam={0: HDMI}, gravam={1: MICROFONE})
    som.rodar()
    assert som.alvos == ["hw:CARD=vc4hdmi0,DEV=0", "hw:CARD=Mic,DEV=0"]


def testSemMicrofoneAindaConfiguraASaida(som: Som) -> None:
    som.placas(tocam={0: HDMI}, gravam={})
    som.rodar()
    assert som.alvos[0] == "hw:CARD=vc4hdmi0,DEV=0"


def testMostrarReconheceOQueOProprioScriptGravou(som: Som) -> None:
    som.placas(tocam={2: DONGLE}, gravam={3: MICROFONE})
    assert "Saída do sistema hoje: padrão do ALSA" in som.rodar("--mostrar")
    som.rodar()
    texto = som.rodar("--mostrar")
    assert "Saída do sistema hoje: hw:CARD=Device,DEV=0" in texto
    assert "Microfone do sistema hoje: hw:CARD=Mic,DEV=0" in texto


def testMostrarLeOArquivoAntigoPeloNumero(som: Som) -> None:
    som.placas(tocam={2: DONGLE}, gravam={2: DONGLE})
    som.conf.write_text('pcm.!default {\n    type plug\n    slave.pcm "hw:2,0"\n}\n')
    assert "Saída do sistema hoje: hw:2,0" in som.rodar("--mostrar")
