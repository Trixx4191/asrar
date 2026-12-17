"""Voice activity detection with Silero VAD v5 (2 MB ONNX, MIT), on the server.

The desktop client streams the microphone continuously while voice mode is on
(localhost only); this says, every 32 ms, how likely that frame is speech.
"""
import threading

import numpy as np

from . import MODEL_DIR, SAMPLE_RATE

MODEL_PATH = MODEL_DIR / "silero_vad.onnx"
FRAME = 512          # samples per decision at 16 kHz (32 ms)
CONTEXT = 64         # v5 looks at the tail of the previous frame too
FRAME_MS = FRAME * 1000 // SAMPLE_RATE

_session = None
_lock = threading.Lock()


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return MODEL_PATH.is_file()


def _get_session():
    global _session
    with _lock:
        if _session is None:
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.inter_op_num_threads = 1
            options.intra_op_num_threads = 1
            options.log_severity_level = 3
            _session = ort.InferenceSession(str(MODEL_PATH), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        return _session


class StreamVad:
    """Feed int16 PCM in any chunk size; get one speech probability per 32 ms frame."""

    def __init__(self):
        self.session = _get_session()
        self.reset()

    def reset(self) -> None:
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros(CONTEXT, dtype=np.float32)
        self.pending = np.zeros(0, dtype=np.float32)

    def feed(self, pcm16: bytes) -> list[tuple[float, bytes]]:
        """[(probability, that frame's pcm16 bytes), ...]"""
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        self.pending = np.concatenate([self.pending, audio])
        results = []
        sr = np.array(SAMPLE_RATE, dtype=np.int64)
        while len(self.pending) >= FRAME:
            frame, self.pending = self.pending[:FRAME], self.pending[FRAME:]
            x = np.concatenate([self.context, frame])[None, :]
            output, self.state = self.session.run(None, {"input": x, "state": self.state, "sr": sr})
            self.context = frame[-CONTEXT:]
            results.append((float(output[0][0]), (frame * 32768.0).astype(np.int16).tobytes()))
        return results
