"""Real-time voice: turn detection, speech-to-text, text-to-speech.

Audio in is 16 kHz mono 16-bit PCM from the desktop client; audio out is the
TTS voice's native rate (Piper medium voices: 22.05 kHz), also 16-bit PCM.
Models live in data/voice/ (not in git).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "data" / "voice"
SAMPLE_RATE = 16000
