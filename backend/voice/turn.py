"""Semantic end-of-turn detection with Pipecat's Smart Turn v3 (8 MB ONNX, BSD-2).

Silence alone is a poor signal: people pause mid-sentence. Smart Turn listens to
the last 8 s of audio and says whether the speaker sounds finished, so a short
pause can end the turn when the sentence is complete, and a trailing "and..."
waits. Features are Whisper log-mel spectrograms, computed here in numpy so no
torch or transformers is needed.
"""
import threading
import time

import numpy as np

from . import MODEL_DIR, SAMPLE_RATE

MODEL_PATH = MODEL_DIR / "smart-turn-v3.2-cpu.onnx"
WINDOW_SECONDS = 8
N_FFT, HOP, N_MELS = 400, 160, 80

_session = None
_lock = threading.Lock()
_mel = None


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return MODEL_PATH.is_file()


def _mel_filters() -> np.ndarray:
    """Slaney-style mel filterbank, as librosa.filters.mel(sr=16000, n_fft=400, n_mels=80)."""
    global _mel
    if _mel is not None:
        return _mel
    def hz_to_mel(f):
        f = np.asarray(f, dtype=np.float64)
        mel = f / (200.0 / 3)
        log_region = f >= 1000.0
        return np.where(log_region, 15.0 + np.log(np.maximum(f, 1e-10) / 1000.0) / (np.log(6.4) / 27.0), mel)

    def mel_to_hz(m):
        m = np.asarray(m, dtype=np.float64)
        f = m * (200.0 / 3)
        log_region = m >= 15.0
        return np.where(log_region, 1000.0 * np.exp((np.log(6.4) / 27.0) * (m - 15.0)), f)

    fft_freqs = np.linspace(0, SAMPLE_RATE / 2, N_FFT // 2 + 1)
    mel_points = mel_to_hz(np.linspace(hz_to_mel(0.0), hz_to_mel(SAMPLE_RATE / 2), N_MELS + 2))
    fdiff = np.diff(mel_points)
    ramps = mel_points[:, None] - fft_freqs[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    weights = np.maximum(0, np.minimum(lower, upper))
    weights *= (2.0 / (mel_points[2:N_MELS + 2] - mel_points[:N_MELS]))[:, None]
    _mel = weights.astype(np.float32)
    return _mel


def log_mel(audio: np.ndarray) -> np.ndarray:
    """Whisper's log-mel features: (80, frames)."""
    padded = np.pad(audio, (N_FFT // 2, N_FFT // 2), mode="reflect")
    window = np.hanning(N_FFT + 1)[:-1].astype(np.float32)  # periodic Hann
    frames = 1 + (len(padded) - N_FFT) // HOP
    index = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
    spectrum = np.fft.rfft(padded[index] * window, axis=1)
    power = (np.abs(spectrum) ** 2).T[:, :-1]  # Whisper drops the last frame
    mel = _mel_filters() @ power
    log_spec = np.log10(np.maximum(mel, 1e-10))
    log_spec = np.maximum(log_spec, log_spec.max() - 8.0)
    return ((log_spec + 4.0) / 4.0).astype(np.float32)


def features(audio: np.ndarray) -> np.ndarray:
    samples = WINDOW_SECONDS * SAMPLE_RATE
    audio = audio[-samples:]
    if len(audio) < samples:
        audio = np.pad(audio, (samples - len(audio), 0))  # pad at the start, like the reference
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    return log_mel(audio.astype(np.float32))[None, :, :]


def _get_session():
    global _session
    with _lock:
        if _session is None:
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            options.inter_op_num_threads = 1
            options.intra_op_num_threads = 4
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            options.log_severity_level = 3
            _session = ort.InferenceSession(str(MODEL_PATH), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        return _session


def finished_probability(pcm16: bytes) -> tuple[float, float]:
    """How likely the speaker has finished (0..1), and the time taken in ms."""
    started = time.perf_counter()
    audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) < SAMPLE_RATE // 4:
        return 0.0, 0.0
    output = _get_session().run(None, {"input_features": features(audio)})[0]
    probability = float(np.asarray(output).reshape(-1)[0])
    return probability, round((time.perf_counter() - started) * 1000, 1)


def warm_up() -> None:
    if available():
        finished_probability(np.zeros(SAMPLE_RATE, dtype=np.int16).tobytes())
