"""Voice chat: speakable chunks, turn detection features, the /voice/ws
protocol (with speech recognition stubbed, so no audio leaves the machine),
and voice-mode turns in the agent."""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")
os.environ.setdefault("ASRAR_ROUTINES", "0")

import numpy as np

from voice import stt, text as voice_text, tts, turn, vad


class SpeakableTextTest(unittest.TestCase):
    def test_markdown_code_and_links_are_not_read_out(self):
        spoken = voice_text.speakable("**Done!** See [the docs](https://x.io/a) or https://y.io.\n\n```py\nprint(1)\n```")
        self.assertNotIn("*", spoken)
        self.assertNotIn("https", spoken)
        self.assertNotIn("print", spoken)
        self.assertIn("the docs", spoken)
        self.assertIn("I've put the code in the chat", spoken)

    def test_secret_references_are_never_spoken(self):
        self.assertNotIn("secret", voice_text.speakable("Your password {{secret:abc123}} is saved."))

    def test_first_chunk_is_cut_early_then_whole_sentences(self):
        chunker = voice_text.Chunker()
        chunks = []
        for token in "Sure thing, I can do that for you. It takes a minute. Done".split(" "):
            chunks += chunker.feed(token + " ")
        chunks += chunker.flush()
        self.assertEqual(chunks[0], "Sure thing, I can do that for you.")  # clause too short to cut alone
        chunker = voice_text.Chunker()
        early = chunker.feed("Okay so the first thing to know, ")
        self.assertEqual(early, ["Okay so the first thing to know,"])
        self.assertEqual(chunker.feed("is this. And then that. "), ["is this.", "And then that."])

    def test_unfinished_code_block_is_held_back(self):
        chunker = voice_text.Chunker()
        self.assertEqual(chunker.feed("Here it is:\n```python\nx = 1. y = 2. "), ["Here it is:"])
        rest = chunker.feed("\n```\nThat's all. ") + chunker.flush()
        self.assertEqual(rest, ["I've put the code in the chat.", "That's all."])


class SttHelpersTest(unittest.TestCase):
    def test_silence_hallucinations_are_dropped(self):
        for heard in ["Thank you.", " you ", "Thanks for watching!", ""]:
            self.assertEqual(stt.clean(heard), "")
        self.assertEqual(stt.clean("Open  my inbox."), "Open my inbox.")

    def test_wav_header(self):
        wav = stt.wav_bytes(b"\x00\x00" * 160)
        self.assertTrue(wav.startswith(b"RIFF") and b"WAVE" in wav[:16])

    def test_too_short_audio_is_not_sent(self):
        self.assertEqual(asyncio.run(stt.transcribe(b"\x00\x00" * 100)), ("", 0.0))


class TurnFeaturesTest(unittest.TestCase):
    def test_whisper_features_shape_and_range(self):
        audio = np.sin(np.linspace(0, 600, 16000 * 2)).astype(np.float32) * 0.3
        features = turn.features(audio)
        self.assertEqual(features.shape, (1, 80, 800))
        self.assertLessEqual(float(features.max()), 2.0)
        self.assertGreaterEqual(float(features.min()), -1.5)

    @unittest.skipUnless(turn.available(), "Smart Turn model not installed")
    def test_probability_is_bounded(self):
        probability, _ = turn.finished_probability((np.random.randn(16000) * 2000).astype(np.int16).tobytes())
        self.assertTrue(0.0 <= probability <= 1.0)


@unittest.skipUnless(vad.available(), "Silero VAD model not installed")
class VadTest(unittest.TestCase):
    def test_silence_is_not_speech_and_frames_are_32ms(self):
        stream = vad.StreamVad()
        results = stream.feed(np.zeros(16000, dtype=np.int16).tobytes())
        self.assertEqual(len(results), 16000 // vad.FRAME)
        self.assertTrue(all(probability < 0.3 for probability, _ in results))

    @unittest.skipUnless(tts.available(), "Piper voice not installed")
    def test_speech_is_detected(self):
        pcm, rate, _ = tts.synthesize_all("Hello there, this is a test of speech detection.")
        audio = np.frombuffer(pcm, np.int16).astype(np.float32)
        resampled = np.interp(np.arange(0, len(audio), rate / 16000), np.arange(len(audio)), audio).astype(np.int16)
        probabilities = [p for p, _ in vad.StreamVad().feed(resampled.tobytes())]
        self.assertGreater(max(probabilities), 0.8)


def _speech_16k(sentence: str) -> np.ndarray:
    pcm, rate, _ = tts.synthesize_all(sentence)
    audio = np.frombuffer(pcm, np.int16).astype(np.float32)
    return np.interp(np.arange(0, len(audio), rate / 16000), np.arange(len(audio)), audio).astype(np.int16)


@unittest.skipUnless(tts.available() and vad.available(), "voice models not installed")
class VoiceSocketTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from api.server import app
        cls.client = TestClient(app)

    def connect(self, **kwargs):
        ws = self.client.websocket_connect("/voice/ws", **kwargs)
        return ws

    def hello(self, ws):
        ws.send_text(json.dumps({"type": "hello", "client": "desktop-v1"}))
        ready = json.loads(ws.receive_text())
        self.assertEqual(ready["type"], "ready")
        return ready

    def test_status(self):
        status = self.client.get("/voice/status").json()
        self.assertIn("stt", status)
        self.assertTrue(status["tts"]["ready"])

    def test_untrusted_origin_and_missing_hello_are_refused(self):
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect):
            with self.connect(headers={"origin": "https://evil.example"}) as ws:
                ws.receive_text()
        with self.connect() as ws:
            ws.send_text(json.dumps({"type": "hello", "client": "someone-else"}))
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_text()

    def test_speak_streams_tagged_audio(self):
        with self.connect() as ws:
            self.hello(ws)
            ws.send_text(json.dumps({"type": "speak", "id": 42, "text": "On it."}))
            start = json.loads(ws.receive_text())
            self.assertEqual((start["type"], start["id"]), ("audio_start", 42))
            audio = 0
            while True:
                frame = ws.receive()
                if frame.get("bytes"):
                    self.assertEqual(int.from_bytes(frame["bytes"][:4], "little"), 42)
                    audio += len(frame["bytes"]) - 4
                else:
                    message = json.loads(frame["text"])
                    if message["type"] == "audio_end":
                        break
            self.assertGreater(audio, start["sample_rate"] // 4)  # at least ~0.1 s of speech

    def test_spoken_turn_is_detected_and_transcribed(self):
        heard = []

        async def fake_transcribe(pcm, **kwargs):
            heard.append(len(pcm))
            return "Open my calendar.", 12.0

        speech = _speech_16k("Open my calendar and show me Friday.")
        quiet = np.zeros(int(16000 * 1.4), dtype=np.int16)
        stream = np.concatenate([quiet[:8000], speech, quiet]).tobytes()
        with mock.patch.object(stt, "transcribe", fake_transcribe), \
                mock.patch.object(stt, "available", lambda: (True, "")), \
                mock.patch.object(stt, "warm_connection", mock.AsyncMock()):
            with self.connect() as ws:
                self.hello(ws)
                for offset in range(0, len(stream), 1024):
                    ws.send_bytes(stream[offset:offset + 1024])
                kinds = []
                while True:
                    message = json.loads(ws.receive_text())
                    if message["type"] == "listening":
                        continue
                    kinds.append(message["type"])
                    if message["type"] == "transcript":
                        break
        self.assertEqual(kinds[0], "speech_start")
        self.assertIn("thinking", kinds)
        self.assertEqual(message["text"], "Open my calendar.")
        self.assertEqual(len(heard), 1)                   # the speculative transcription was reused
        self.assertGreater(heard[0], len(speech) * 2 * 0.8)  # the whole utterance, not a fragment


class VoiceAgentTest(unittest.TestCase):
    def test_voice_prompt_and_preferences(self):
        from core import agent
        from core.preferences import Preferences
        prompt = agent._environment_prompt("full-access", agent.TaskOptions(voice=True), False)
        self.assertIn("Voice mode is on", prompt)
        self.assertNotIn("Voice mode is on", agent._environment_prompt("full-access", agent.TaskOptions(), False))
        prefs = Preferences()
        self.assertEqual(prefs.voice_model, "groq-code")
        self.assertTrue(prefs.voice_barge_in)

    def test_voice_turns_skip_the_writing_skill_and_stay_small(self):
        from core import agent
        message = "Write a short LinkedIn post announcing our new product."
        typed, _ = agent._candidate_system_prompt("groq", message, "")
        spoken, skills = agent._candidate_system_prompt("groq", message, "", voice=True)
        self.assertLessEqual(len(spoken), len(typed))
        self.assertLess(len(spoken), 12000)
        from core import writing_style
        self.assertNotIn(writing_style.SKILL_NAME, skills)

    def test_chat_request_carries_voice_flag(self):
        from api.routes.chat import ChatRequest
        self.assertTrue(ChatRequest(message="hi", voice=True).voice)
        self.assertFalse(ChatRequest(message="hi").voice)


if __name__ == "__main__":
    unittest.main()
