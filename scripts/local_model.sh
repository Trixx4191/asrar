#!/usr/bin/env bash
# Start/stop/status for Asrar's project-local LFM3 llama.cpp server.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL="$ROOT/models/lfm3-1.7b/LFM3-1.7B-Q4_K_M.gguf"
CPU_RUNTIME="$ROOT/bin/llama.cpp"
VULKAN_RUNTIME="$ROOT/bin/llama.cpp-vulkan"
RUNTIME="$CPU_RUNTIME"
GPU_ARGS=()
if [[ -x "$VULKAN_RUNTIME/llama-server" ]]; then
  VULKAN_DEVICES="$(LD_LIBRARY_PATH="$VULKAN_RUNTIME${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$VULKAN_RUNTIME/llama-server" --list-devices 2>/dev/null || true)"
  if grep -Eq 'Vulkan[0-9]+:' <<<"$VULKAN_DEVICES"; then
    RUNTIME="$VULKAN_RUNTIME"
    GPU_ARGS=(--n-gpu-layers "${LLAMA_GPU_LAYERS:-all}" --device "${LLAMA_GPU_DEVICE:-Vulkan0}")
  fi
fi
SERVER="$RUNTIME/llama-server"
PIDFILE="$ROOT/logs/asrar-local-model.pid"
LOGFILE="$ROOT/logs/asrar-local-model.log"
HOST="${LLAMA_HOST:-127.0.0.1}"
PORT="${LLAMA_PORT:-9931}"
CTX_SIZE="${LLAMA_CTX_SIZE:-32768}"
THREADS="${LLAMA_THREADS:-4}"
PARALLEL="${LLAMA_PARALLEL:-1}"
HEALTH_URL="http://$HOST:$PORT/health"

mkdir -p "$ROOT/logs"
export LD_LIBRARY_PATH="$RUNTIME${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

is_running() {
  [[ -f "$PIDFILE" ]] || return 1
  local pid
  pid="$(cat "$PIDFILE")"
  [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null
}

case "${1:-status}" in
  start)
    if [[ ! -s "$MODEL" ]]; then
      echo "Model file missing: $MODEL" >&2
      exit 1
    fi
    if [[ ! -x "$SERVER" ]]; then
      echo "llama-server missing: $SERVER" >&2
      exit 1
    fi
    if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
      echo "LFM3 is already serving at http://$HOST:$PORT/v1"
      exit 0
    fi
    if is_running; then
      echo "Saved server process is running (PID $(cat "$PIDFILE")), but its health endpoint is not responding." >&2
      echo "See $LOGFILE" >&2
      exit 1
    fi
    rm -f "$PIDFILE"
    nohup "$SERVER" \
      --model "$MODEL" \
      --alias LFM3-1.7B \
      --ctx-size "$CTX_SIZE" \
      --threads "$THREADS" \
      --parallel "$PARALLEL" \
      "${GPU_ARGS[@]}" \
      --host "$HOST" \
      --port "$PORT" \
      >"$LOGFILE" 2>&1 </dev/null &
    echo "$!" > "$PIDFILE"
    for _ in $(seq 1 120); do
      if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
        echo "LFM3 is ready at http://$HOST:$PORT/v1 (PID $(cat "$PIDFILE"))"
        exit 0
      fi
      if ! is_running; then
        echo "llama-server exited during startup. Recent log output:" >&2
        tail -40 "$LOGFILE" >&2 || true
        rm -f "$PIDFILE"
        exit 1
      fi
      sleep 1
    done
    echo "Timed out waiting for llama-server. Recent log output:" >&2
    tail -40 "$LOGFILE" >&2 || true
    exit 1
    ;;
  stop)
    if ! is_running; then
      rm -f "$PIDFILE"
      echo "LFM3 is not running."
      exit 0
    fi
    pid="$(cat "$PIDFILE")"
    if ! ps -p "$pid" -o args= | grep -Fq "$MODEL"; then
      echo "PID file does not point to Asrar's llama-server; leaving process untouched." >&2
      exit 1
    fi
    kill -TERM "$pid"
    for _ in $(seq 1 15); do
      if ! kill -0 "$pid" 2>/dev/null; then
        rm -f "$PIDFILE"
        echo "LFM3 stopped."
        exit 0
      fi
      sleep 1
    done
    echo "LFM3 is still shutting down (PID $pid)."
    ;;
  status)
    if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
      echo "LFM3 is ready at http://$HOST:$PORT/v1"
    elif is_running; then
      echo "llama-server process is running (PID $(cat "$PIDFILE")); health endpoint is not ready."
      exit 1
    else
      echo "LFM3 is stopped."
      exit 1
    fi
    ;;
  logs)
    tail -n 80 -f "$LOGFILE"
    ;;
  *)
    echo "Usage: $0 {start|stop|status|logs}" >&2
    exit 2
    ;;
esac
