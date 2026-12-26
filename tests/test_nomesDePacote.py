"""Os motores opcionais importam o pacote pelo nome que ele tem no PyPI.

Os pacotes nao estao no ambiente de teste, entao entram falsos: o que se confere
e o nome pedido, que uma troca para camelCase ja quebrou sem ninguem ver.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

from roboteye.hearing.whisperEars import WhisperEars


def testWhisperCarrega(monkeypatch) -> None:
    falso = SimpleNamespace(WhisperModel=lambda *a, **k: "modelo")
    monkeypatch.setitem(sys.modules, "faster_whisper", falso)
    ouvido = WhisperEars("base")
    ouvido.warmUp()
    assert ouvido.modelo == "modelo"


def testKokoroPedeONomeCerto(monkeypatch, tmp_path) -> None:
    from roboteye.speech import kokoroEngine

    falso = SimpleNamespace(
        Kokoro=lambda *a: SimpleNamespace(get_voices=lambda: ["pf_dora"]),
    )
    monkeypatch.setitem(sys.modules, "kokoro_onnx", falso)
    monkeypatch.setattr(kokoroEngine, "ensureFiles", lambda *a: None)
    ajustes = SimpleNamespace(
        speaker="pf_dora",
        language="pt",
        modelPath=tmp_path,
        resolvedConfigPath=lambda: tmp_path,
    )
    motor = kokoroEngine.KokoroEngine(ajustes)
    motor.warmUp()
    assert motor.kokoro is not None
