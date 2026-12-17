"""
Route: /voice
GET /voice/status — what is installed and ready
WS  /voice/ws     — one voice session: mic audio in, transcripts and speech out

The client streams the microphone continuously (16 kHz mono int16 PCM, binary
frames) while voice mode is on. The server finds speech (Silero VAD), decides
when the user has finished (a short pause plus Smart Turn, or a long silence),
transcribes the utterance (started speculatively at the pause) and speaks
replies with Piper. The chat turn itself goes through /chat/stream with
voice: true, so tool cards, approvals and history work as for typed messages.

client → server (JSON text frames)
  {"type": "hello", "client": "desktop-v1"}   first frame, required
  <binary>                                    mic audio
  {"type": "playing", "value": bool}          the client is (not) playing speech
  {"type": "mute", "value": bool}             ignore the mic while muted
  {"type": "speak", "id": n, "text": "..."}   say this (queued, in order)
  {"type": "cancel"}                          stop speaking, drop queued speech
  {"type": "config"}                          preferences changed: reload them
  {"type": "start"|"pause"|"end"}             manual turn control (no VAD), for tests
server → client
  {"type": "ready", ...status}
  {"type": "speech_start", "barge_in": bool}  the user started talking
  {"type": "listening", "level": 0..1}        ~8×/s while the user talks (for the orb)
  {"type": "thinking"}                        the user paused; deciding / transcribing
  {"type": "turn", "complete": bool, "probability": p, "ms": t}
  {"type": "transcript", "text": "...", "timings": {...}}
  {"type": "audio_start", "id": n, "sample_rate": r}, <binary: uint32 id LE + int16 PCM>…, {"type": "audio_end", "id": n}
  {"type": "error", "message": "..."}
"""
import asyncio
import json
import struct
import time

import numpy as np
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from core.preferences import load_preferences
from voice import SAMPLE_RATE, stt, tts, turn, vad

router = APIRouter()

MAX_UTTERANCE_BYTES = 60 * SAMPLE_RATE * 2   # one minute of speech
COMPLETE_THRESHOLD = 0.5
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}

SPEECH_PROB, SILENCE_PROB = 0.5, 0.35
START_FRAMES = 3            # ~96 ms of speech starts an utterance
BARGE_FRAMES = 7            # ~224 ms while Asrār is talking (echo is not the user)
PAUSE_MS = 224              # short silence: ask Smart Turn
PREROLL_FRAMES = 10         # ~320 ms kept from before speech was detected
MIN_UTTERANCE_MS = 300


def status() -> dict:
    stt_ok, stt_message = stt.available()
    return {
        "stt": {"ready": stt_ok, "engine": "groq", "model": stt.GROQ_MODEL, "message": stt_message},
        "tts": {"ready": tts.available(), "engine": "piper", "voices": tts.voices(),
                "message": "" if tts.available() else "Install piper-tts and a Piper voice in data/voice/."},
        "vad": {"ready": vad.available(), "engine": "silero-vad-v5"},
        "turn": {"ready": turn.available(), "engine": "smart-turn-v3.2"},
        "ready": stt_ok and tts.available() and vad.available(),
    }


@router.get("/status")
async def voice_status():
    return status()


def _trusted(websocket: WebSocket) -> bool:
    from api.server import TRUSTED_ORIGINS
    if websocket.url.hostname not in LOCAL_HOSTS:
        return False
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    return origin in TRUSTED_ORIGINS or origin == f"http://{websocket.headers.get('host', '')}"


class VoiceSession:
    def __init__(self, websocket: WebSocket):
        self.ws = websocket
        self.prefs = load_preferences()
        self.send_lock = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()
        # listening
        self.vad = vad.StreamVad() if vad.available() else None
        self.audio = bytearray()       # the current utterance
        self.tail = bytearray()        # silence after a pause (added back if speech resumes)
        self.preroll: list[bytes] = []
        self.in_speech = False
        self.speech_frames = 0
        self.silence_ms = 0
        self.paused_checked = False    # Smart Turn already asked for this silence
        self.utterance = 0             # bumps whenever the utterance changes
        self.transcribed = -1
        self.pending_stt: tuple[int, asyncio.Task] | None = None
        self.levels: list[float] = []
        self.muted = False
        self.playing = False
        # speaking
        self.generation = 0            # bumps on cancel: queued speech from before is dropped
        self.speech: asyncio.Queue = asyncio.Queue()

    async def send(self, payload: dict) -> None:
        async with self.send_lock:
            await self.ws.send_text(json.dumps(payload))

    async def send_audio(self, speech_id: int, pcm: bytes) -> None:
        async with self.send_lock:
            await self.ws.send_bytes(struct.pack("<I", speech_id & 0xFFFFFFFF) + pcm)

    def spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # --------------------------------------------------------- VAD / turns

    async def on_audio(self, pcm: bytes) -> None:
        if self.vad is None or self.muted:
            return
        for probability, frame in self.vad.feed(pcm):
            await self.on_frame(probability, frame)

    def _end_speech(self) -> None:
        self.in_speech = False
        self.speech_frames = 0

    async def on_frame(self, probability: float, frame: bytes) -> None:
        if not self.in_speech:
            self.preroll = (self.preroll + [frame])[-PREROLL_FRAMES:]
            self.speech_frames = self.speech_frames + 1 if probability >= SPEECH_PROB else 0
            needed = BARGE_FRAMES if self.playing else START_FRAMES
            if self.speech_frames >= needed:
                self.in_speech = True
                self.utterance += 1
                self.audio = bytearray(b"".join(self.preroll))
                self.tail = bytearray()
                self.preroll = []
                self.silence_ms = 0
                self.paused_checked = False
                self.pending_stt = None
                await self.send({"type": "speech_start", "barge_in": self.playing})
            return
        # Silence after a pause is held aside, so the utterance (and its
        # speculative transcription) stays the same unless the user talks again.
        if self.silence_ms >= PAUSE_MS and probability < SPEECH_PROB:
            self.tail.extend(frame)
        elif len(self.audio) < MAX_UTTERANCE_BYTES:
            if self.tail:
                self.audio.extend(self.tail)
                self.tail.clear()
            self.audio.extend(frame)
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        self.levels.append(float(np.sqrt(np.mean(samples ** 2)) / 32768.0))
        if len(self.levels) >= 4:
            await self.send({"type": "listening", "level": round(min(1.0, max(self.levels) * 6), 3)})
            self.levels = []
        if probability >= SPEECH_PROB:
            if self.silence_ms >= PAUSE_MS:
                self.utterance += 1        # talking again: pending decisions are stale
            self.silence_ms = 0
            self.paused_checked = False
            return
        if probability < SILENCE_PROB:
            self.silence_ms += vad.FRAME_MS
        if self.silence_ms >= PAUSE_MS and not self.paused_checked:
            self.paused_checked = True
            await self.send({"type": "thinking"})
            self.spawn(self.on_pause(self.utterance, time.perf_counter()))
        if self.silence_ms >= self.prefs.voice_endpoint_ms:
            self._end_speech()
            self.spawn(self.transcribe(self.utterance, time.perf_counter(), forced=True))

    def _stt_task(self) -> tuple[int, asyncio.Task]:
        """Transcription of the audio so far, shared while no new audio arrives.
        Started speculatively at a pause, alongside turn detection."""
        size = len(self.audio)
        if self.pending_stt and self.pending_stt[0] == size:
            return self.pending_stt
        task = asyncio.create_task(stt.transcribe(bytes(self.audio), prompt=f"{self.prefs.agent_name}, Asrar."))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        self.pending_stt = (size, task)
        return self.pending_stt

    def _long_enough(self) -> bool:
        return len(self.audio) >= MIN_UTTERANCE_MS * SAMPLE_RATE // 1000 * 2

    async def on_pause(self, utterance: int, started: float) -> None:
        if not self._long_enough():
            return
        if stt.available()[0]:
            self._stt_task()
        if not turn.available():
            return
        probability, ms = await asyncio.to_thread(turn.finished_probability, bytes(self.audio))
        if utterance != self.utterance:
            return  # the user kept talking
        complete = probability >= COMPLETE_THRESHOLD
        await self.send({"type": "turn", "complete": complete, "probability": round(probability, 3), "ms": ms})
        if complete:
            self._end_speech()
            await self.transcribe(utterance, started, turn_ms=ms)

    async def transcribe(self, utterance: int, started: float, turn_ms: float | None = None,
                         forced: bool = False) -> None:
        if self.transcribed >= utterance:
            return
        self.transcribed = utterance
        if not self._long_enough():
            return
        size, task = self._stt_task()
        try:
            text, stt_ms = await task
        except stt.SttError as exc:
            await self.send({"type": "error", "message": str(exc)})
            return
        finally:
            self.pending_stt = None
        await self.send({"type": "transcript", "text": text, "utterance": utterance, "timings": {
            "turn_ms": turn_ms, "stt_ms": stt_ms, "forced": forced,
            "audio_ms": round(size / 2 / SAMPLE_RATE * 1000),
            "server_ms": round((time.perf_counter() - started) * 1000, 1)}})

    # ------------------------------------------------------------ speaking

    async def speaker(self) -> None:
        while True:
            generation, speech_id, text = await self.speech.get()
            if generation != self.generation or not text.strip():
                continue
            try:
                await self.say(generation, speech_id, text)
            except (WebSocketDisconnect, RuntimeError):
                return
            except Exception as exc:  # a bad voice file shouldn't end the session
                await self.send({"type": "error", "message": f"Speech failed: {str(exc)[:200]}"})

    async def say(self, generation: int, speech_id: int, text: str) -> None:
        loop = asyncio.get_running_loop()
        chunks: asyncio.Queue = asyncio.Queue()
        name, speed = self.prefs.voice_name, self.prefs.voice_speed
        started = time.perf_counter()

        def produce():
            try:
                for pcm, rate in tts.synthesize(text, name, speed):
                    if generation != self.generation:
                        break
                    loop.call_soon_threadsafe(chunks.put_nowait, (pcm, rate))
            finally:
                loop.call_soon_threadsafe(chunks.put_nowait, None)

        producer = loop.run_in_executor(None, produce)
        first = True
        while (item := await chunks.get()) is not None:
            if generation != self.generation:
                continue
            pcm, rate = item
            if first:
                await self.send({"type": "audio_start", "id": speech_id, "sample_rate": rate,
                                 "tts_ms": round((time.perf_counter() - started) * 1000, 1)})
                first = False
            step = rate // 4 * 2  # ~0.25 s frames keep cancellation quick
            for offset in range(0, len(pcm), step):
                if generation != self.generation:
                    break
                await self.send_audio(speech_id, pcm[offset:offset + step])
        await producer
        if not first and generation == self.generation:
            await self.send({"type": "audio_end", "id": speech_id})

    # -------------------------------------------------------------- frames

    async def handle(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "speak":
            await self.speech.put((self.generation, int(message.get("id") or 0), str(message.get("text") or "")[:2000]))
        elif kind == "cancel":
            self.generation += 1
            while not self.speech.empty():
                self.speech.get_nowait()
        elif kind == "playing":
            self.playing = bool(message.get("value"))
        elif kind == "mute":
            self.muted = bool(message.get("value"))
            if self.muted:
                self._end_speech()
                self.preroll = []
        elif kind == "config":
            self.prefs = load_preferences()
        elif kind == "ping":
            await self.send({"type": "pong"})
        # Manual turn control: audio frames go straight to the utterance.
        elif kind == "start":
            self.vad = None
            self.utterance += 1
            self.audio = bytearray()
            self.pending_stt = None
        elif kind == "pause":
            self.spawn(self.on_pause(self.utterance, time.perf_counter()))
        elif kind == "end":
            self.spawn(self.transcribe(self.utterance, time.perf_counter(), forced=True))


def _warm() -> None:
    try:
        tts.warm_up(load_preferences().voice_name)
        turn.warm_up()
    except Exception:
        pass


@router.websocket("/ws")
async def voice_socket(websocket: WebSocket):
    if not _trusted(websocket):
        await websocket.close(code=4403)
        return
    await websocket.accept()
    try:
        hello = json.loads(await asyncio.wait_for(websocket.receive_text(), timeout=10))
    except Exception:
        await websocket.close(code=4400)
        return
    if hello.get("type") != "hello" or hello.get("client") != "desktop-v1":
        await websocket.close(code=4403)
        return
    await asyncio.gather(asyncio.to_thread(_warm), stt.warm_connection())
    session = VoiceSession(websocket)
    await session.send({"type": "ready", **status(), "endpoint_ms": session.prefs.voice_endpoint_ms,
                        "barge_in": session.prefs.voice_barge_in})
    speaker = asyncio.create_task(session.speaker())
    try:
        while True:
            frame = await websocket.receive()
            if frame.get("type") == "websocket.disconnect":
                break
            if frame.get("bytes") is not None:
                if session.vad is not None:
                    await session.on_audio(frame["bytes"])
                elif len(session.audio) < MAX_UTTERANCE_BYTES:
                    session.audio.extend(frame["bytes"])
            elif frame.get("text"):
                try:
                    message = json.loads(frame["text"])
                except ValueError:
                    continue
                await session.handle(message)
    except WebSocketDisconnect:
        pass
    finally:
        session.generation += 1
        speaker.cancel()
        for task in list(session.tasks):
            task.cancel()
