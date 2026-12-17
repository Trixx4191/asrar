// One voice session with the backend's /voice/ws: streams the microphone
// (16 kHz mono int16), receives transcripts, and plays speech as it arrives.
// Speech detection and turn-taking run on the (local) backend.

import { API } from "../api";

const MIC_WORKLET = `
class AsrarMic extends AudioWorkletProcessor {
  constructor() { super(); this.buffer = new Int16Array(512); this.length = 0; }
  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (input) {
      for (let i = 0; i < input.length; i++) {
        const s = Math.max(-1, Math.min(1, input[i]));
        this.buffer[this.length++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.length === 512) { this.port.postMessage(this.buffer.buffer.slice(0)); this.length = 0; }
      }
    }
    return true;
  }
}
registerProcessor("asrar-mic", AsrarMic);
`;

export class VoiceClient {
  constructor(handlers = {}) {
    this.handlers = handlers;     // onState, onLevel, onTranscript, onSpeechStart, onError, onReady, onTiming
    this.ws = null;
    this.state = "off";
    this.muted = false;
    this.nextSpeechId = 1;
    this.outstanding = new Set(); // speech ids sent but not finished playing
    this.sources = new Set();
    this.playhead = 0;
    this.rates = {};
    this.firstAudioAt = null;
  }

  emit(name, ...args) { this.handlers[name]?.(...args); }

  setState(state) {
    if (state === this.state) return;
    this.state = state;
    this.emit("onState", state);
  }

  async start() {
    if (this.ws) return;
    this.setState("connecting");
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch (error) {
      this.setState("off");
      throw new Error(error?.name === "NotAllowedError"
        ? "Microphone access was blocked. Allow it for Asrār and try again."
        : `No microphone is available (${error?.message || error}).`);
    }
    // Mic at 16 kHz (the browser resamples); playback at the device's own rate.
    this.micContext = new AudioContext({ sampleRate: 16000 });
    this.playContext = new AudioContext();
    const workletUrl = URL.createObjectURL(new Blob([MIC_WORKLET], { type: "application/javascript" }));
    await this.micContext.audioWorklet.addModule(workletUrl);
    URL.revokeObjectURL(workletUrl);
    this.source = this.micContext.createMediaStreamSource(this.stream);
    this.worklet = new AudioWorkletNode(this.micContext, "asrar-mic");
    this.worklet.port.onmessage = event => {
      if (!this.muted && this.ws?.readyState === WebSocket.OPEN) this.ws.send(event.data);
    };
    this.source.connect(this.worklet);

    const url = API.replace(/^http/, "ws") + "/voice/ws";
    await new Promise((resolve, reject) => {
      const ws = new WebSocket(url);
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      let ready = false;
      ws.onopen = () => ws.send(JSON.stringify({ type: "hello", client: "desktop-v1" }));
      ws.onmessage = event => {
        if (typeof event.data !== "string") { this.onAudio(event.data); return; }
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
        if (message.type === "ready") {
          ready = true;
          this.emit("onReady", message);
          this.setState("listening");
          resolve();
        }
        this.onMessage(message);
      };
      ws.onclose = () => {
        if (!ready) reject(new Error("The voice service is not reachable. Is the backend running?"));
        if (this.ws === ws) { this.ws = null; this.stop(); }
      };
      ws.onerror = () => {};
    });
  }

  stop() {
    this.cancelSpeech(false);
    try { this.ws?.close(); } catch { /* closing */ }
    this.ws = null;
    try { this.source?.disconnect(); this.worklet?.disconnect(); } catch { /* already gone */ }
    this.stream?.getTracks().forEach(track => track.stop());
    this.micContext?.close().catch(() => {});
    this.playContext?.close().catch(() => {});
    this.stream = this.micContext = this.playContext = this.source = this.worklet = null;
    this.setState("off");
  }

  send(message) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(message));
  }

  setMuted(muted) {
    this.muted = muted;
    this.send({ type: "mute", value: muted });
    if (this.state === "listening" || this.state === "muted") this.setState(muted ? "muted" : "listening");
  }

  reloadSettings() { this.send({ type: "config" }); }

  // ------------------------------------------------------------- speaking

  speak(text) {
    if (!text || !this.ws) return null;
    const id = this.nextSpeechId++;
    this.outstanding.add(id);
    this.send({ type: "speak", id, text });
    return id;
  }

  get speaking() { return this.outstanding.size > 0 || this.sources.size > 0; }

  cancelSpeech(notify = true) {
    if (notify) this.send({ type: "cancel" });
    this.outstanding.clear();
    for (const source of this.sources) { try { source.stop(); } catch { /* ended */ } }
    this.sources.clear();
    this.playhead = 0;
    this.updatePlaying();
  }

  updatePlaying() {
    const playing = this.speaking;
    if (playing !== this.wasPlaying) {
      this.wasPlaying = playing;
      this.send({ type: "playing", value: playing });
      if (playing) this.setState("speaking");
      else if (this.state === "speaking") this.setState(this.muted ? "muted" : "listening");
    }
  }

  onAudio(buffer) {
    const view = new DataView(buffer);
    const id = view.getUint32(0, true);
    if (!this.outstanding.has(id) || !this.playContext) return;
    const pcm = new Int16Array(buffer, 4);
    const rate = this.rates[id] || 22050;
    const audio = this.playContext.createBuffer(1, pcm.length, rate);
    const channel = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
    const source = this.playContext.createBufferSource();
    source.buffer = audio;
    source.connect(this.playContext.destination);
    const startAt = Math.max(this.playContext.currentTime + 0.03, this.playhead);
    source.start(startAt);
    this.playhead = startAt + audio.duration;
    this.sources.add(source);
    if (this.firstAudioAt == null) {
      this.firstAudioAt = performance.now();
      this.emit("onTiming", { first_audio: this.firstAudioAt });
    }
    source.onended = () => { this.sources.delete(source); this.updatePlaying(); };
    this.updatePlaying();
  }

  // ------------------------------------------------------------- messages

  onMessage(message) {
    switch (message.type) {
      case "speech_start":
        this.emit("onSpeechStart", message);
        if (!this.speaking) this.setState("hearing");
        break;
      case "listening":
        this.emit("onLevel", message.level);
        break;
      case "thinking":
        if (!this.speaking) this.setState("thinking");
        break;
      case "turn":
        if (!message.complete && this.state === "thinking") this.setState("hearing");
        break;
      case "transcript":
        this.firstAudioAt = null;
        this.emit("onTranscript", message.text, message.timings || {});
        if (!message.text && this.state === "thinking") this.setState("listening");
        break;
      case "audio_start":
        this.rates[message.id] = message.sample_rate;
        break;
      case "audio_end":
        this.outstanding.delete(message.id);
        delete this.rates[message.id];
        this.updatePlaying();
        break;
      case "error":
        this.emit("onError", message.message);
        if (this.state === "thinking") this.setState("listening");
        break;
      default:
        break;
    }
  }
}
