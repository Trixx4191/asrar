"""Local text-to-speech with Piper (ONNX, runs on CPU, no torch).

Voices are Piper .onnx files (+ .onnx.json) in data/voice/. Synthesis runs in a
worker thread and yields 16-bit PCM per sentence, so playback starts early.
"""
import threading
import time
from pathlib import Path

from . import MODEL_DIR

DEFAULT_VOICE = "en_US-lessac-medium"
_voices: dict[str, object] = {}
_lock = threading.Lock()


def voices() -> list[str]:
    if not MODEL_DIR.is_dir():
        return []
    return sorted(p.name[:-len(".onnx")] for p in MODEL_DIR.glob("*.onnx")
                  if (p.parent / (p.name + ".json")).is_file())


def available() -> bool:
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return bool(voices())


def _voice_path(name: str | None) -> Path:
    names = voices()
    if not names:
        raise RuntimeError("No Piper voice is installed in data/voice/.")
    chosen = name if name in names else (DEFAULT_VOICE if DEFAULT_VOICE in names else names[0])
    return MODEL_DIR / f"{chosen}.onnx"


def _load(name: str | None):
    path = _voice_path(name)
    with _lock:
        voice = _voices.get(path.name)
        if voice is None:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                from piper import PiperVoice
            voice = PiperVoice.load(str(path))
            _voices[path.name] = voice
        return voice


def sample_rate(name: str | None = None) -> int:
    return int(_load(name).config.sample_rate)


def synthesize(text: str, name: str | None = None, speed: float = 1.0):
    """Yield (pcm16_bytes, sample_rate) per sentence of text."""
    from piper.config import SynthesisConfig
    voice = _load(name)
    speed = min(max(float(speed or 1.0), 0.5), 2.0)
    config = SynthesisConfig(length_scale=1.0 / speed)
    for chunk in voice.synthesize(text, syn_config=config):
        yield chunk.audio_int16_bytes, int(chunk.sample_rate)


def synthesize_all(text: str, name: str | None = None, speed: float = 1.0) -> tuple[bytes, int, float]:
    """All audio for text, its sample rate, and ms until the first sentence was ready."""
    started = time.perf_counter()
    first_ms = None
    parts, rate = [], 22050
    for pcm, rate in synthesize(text, name, speed):
        if first_ms is None:
            first_ms = round((time.perf_counter() - started) * 1000, 1)
        parts.append(pcm)
    return b"".join(parts), rate, first_ms or 0.0


def warm_up(name: str | None = None) -> None:
    if available():
        synthesize_all("Ready.", name)
