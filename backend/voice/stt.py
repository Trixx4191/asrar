"""Speech-to-text. Default: Groq's hosted Whisper large-v3-turbo (free tier,
~0.3 s for a short request; the audio is sent to Groq).

The client streams the utterance while the user talks, so by the time the turn
ends the audio is already here and only the transcription itself is waited on.
"""
import io
import os
import re
import time
import wave

from . import SAMPLE_RATE

GROQ_MODEL = "whisper-large-v3-turbo"
MIN_SECONDS = 0.35

# Whisper "hears" these in silence or noise; never send them to the agent.
_HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!", "bye", "bye.",
    "thank you for watching", "thank you for watching.", ".", "uh", "um", "hmm",
}


class SttError(RuntimeError):
    pass


_client = None
_client_loop = None


def _http():
    """One kept-alive connection to Groq: a fresh TLS handshake per turn costs ~0.3 s."""
    global _client, _client_loop
    import asyncio
    import httpx
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop or _client.is_closed:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0),
                                    limits=httpx.Limits(keepalive_expiry=120))
        _client_loop = loop
    return _client


def _base() -> str:
    return os.getenv("GROQ_API_BASE", "https://api.groq.com/openai/v1").rstrip("/")


async def warm_connection() -> None:
    """Open the connection before the first turn (a free metadata request)."""
    if not available()[0]:
        return
    try:
        await _http().get(f"{_base()}/models", headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"})
    except Exception:
        pass


def available() -> tuple[bool, str]:
    if not os.getenv("GROQ_API_KEY"):
        return False, "Add a Groq API key (Settings → Models) for speech recognition."
    return True, ""


def wav_bytes(pcm16: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm16)
    return buffer.getvalue()


def clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return "" if text.lower().strip(" .!?,") in {h.strip(" .!?,") for h in _HALLUCINATIONS} else text


async def transcribe(pcm16: bytes, *, language: str | None = None, prompt: str | None = None) -> tuple[str, float]:
    """Text for 16 kHz mono PCM, and the time taken in ms."""
    if len(pcm16) < int(MIN_SECONDS * SAMPLE_RATE) * 2:
        return "", 0.0
    ok, message = available()
    if not ok:
        raise SttError(message)
    return await _transcribe_upload(("speech.wav", wav_bytes(pcm16), "audio/wav"), language=language, prompt=prompt)


async def transcribe_file(name: str, content: bytes, mime: str = "application/octet-stream", *,
                          language: str | None = None, prompt: str | None = None) -> tuple[str, float]:
    """Text for a recorded audio file Whisper reads as is (ogg/opus voice
    notes, mp3, m4a, wav, webm…), and the time taken in ms."""
    if not content:
        return "", 0.0
    ok, message = available()
    if not ok:
        raise SttError(message)
    return await _transcribe_upload((name, content, mime), language=language, prompt=prompt)


async def _transcribe_upload(upload: tuple, *, language: str | None, prompt: str | None) -> tuple[str, float]:
    import httpx
    started = time.perf_counter()
    data = {"model": GROQ_MODEL, "response_format": "json", "temperature": "0"}
    if language:
        data["language"] = language
    if prompt:
        data["prompt"] = prompt[:400]
    try:
        response = await _http().post(
            f"{_base()}/audio/transcriptions",
            headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
            data=data,
            files={"file": upload},
        )
    except httpx.HTTPError as exc:
        raise SttError(f"Speech recognition is unreachable ({type(exc).__name__}).") from exc
    if response.status_code == 429:
        raise SttError("Groq's speech recognition rate limit was reached; try again in a minute.")
    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.json().get("error", {}).get("message", "")
        except Exception:
            pass
        raise SttError(f"Speech recognition failed (HTTP {response.status_code}) {detail[:200]}".strip())
    text = clean(response.json().get("text", ""))
    return text, round((time.perf_counter() - started) * 1000, 1)
