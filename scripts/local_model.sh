#!/usr/bin/env bash
# Start/stop/status for Asrar's project-local llama.cpp server.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL_KEY="${2:-local-lfm3-1.7b}"
case "$MODEL_KEY" in
  local-lfm3-1.7b)
    MODEL="$ROOT/models/lfm3-1.7b/LFM3-1.7B-Q4_K_M.gguf"
    MODEL_ALIAS="LFM3-1.7B"
    ;;
  local-qwen25-coder-7b-abliterated)
    MODEL="$ROOT/models/models/Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf"
    MODEL_ALIAS="Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M"
    ;;
  *)
    echo "Unknown local model key: $MODEL_KEY" >&2
    echo "Supported keys: local-lfm3-1.7b, local-qwen25-coder-7b-abliterated" >&2
    exit 2
    ;;
esac
CPU_RUNTIME="$ROOT/bin/llama.cpp"
VULKAN_RUNTIME="$ROOT/bin/llama.cpp-vulkan"
RUNTIME="$CPU_RUNTIME"
GPU_ARGS=()
if [[ -x "$VULKAN_RUNTIME/llama-server" ]]; then
  VULKAN_DEVICES="$(LD_LIBRARY_PATH="$VULKAN_RUNTIME${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$VULKAN_RUNTIME/llama-server" --list-devices 2>/dev/null || true)"
  if grep -Eq 'Vulkan[0-9]+:' <<<"$VULKAN_DEVICES"; then
    RUNTIME="$VULKAN_RUNTIME"
    if [[ -n "${LLAMA_GPU_LAYERS:-}" ]]; then
      GPU_ARGS=(--n-gpu-layers "$LLAMA_GPU_LAYERS" --fit off)
    elif grep -Eiq 'Vega 8|RAVEN' <<<"$VULKAN_DEVICES"; then
      GPU_ARGS=(--n-gpu-layers 8 --fit off)
    fi
    GPU_ARGS+=(--device "${LLAMA_GPU_DEVICE:-Vulkan0}" --flash-attn "${LLAMA_FLASH_ATTN:-off}")
  fi
fi
SERVER="$RUNTIME/llama-server"
PIDFILE="$ROOT/logs/asrar-local-model.pid"
LOGFILE="$ROOT/logs/asrar-local-model.log"
HOST="${LLAMA_HOST:-127.0.0.1}"
PORT="${LLAMA_PORT:-9931}"
default_context_size() {
  local total_kb
  total_kb="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || true)"
  if [[ ! "$total_kb" =~ ^[0-9]+$ ]] || (( total_kb <= 8 * 1024 * 1024 )); then
    echo 4096
  elif (( total_kb <= 16 * 1024 * 1024 )); then
    echo 8192
  elif (( total_kb <= 32 * 1024 * 1024 )); then
    echo 16384
  else
    echo 32768
  fi
}
CTX_SIZE="${LLAMA_CTX_SIZE:-$(default_context_size)}"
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
      SERVED_MODEL="$(curl -fsS --max-time 2 "http://$HOST:$PORT/v1/models" |
        python3 -c 'import json, sys; models = json.load(sys.stdin).get("data", []); print(models[0].get("id", "") if models else "")')"
      if [[ "$SERVED_MODEL" == "$MODEL_ALIAS" ]]; then
        echo "$MODEL_ALIAS is already serving at http://$HOST:$PORT/v1"
        exit 0
      fi
      echo "A different local model is already serving (reported model: ${SERVED_MODEL:-unknown})." >&2
      echo "Switch local models through the Workspace picker, or stop the running server first." >&2
      exit 1
    fi
    if is_running; then
      echo "Saved server process is running (PID $(cat "$PIDFILE")), but its health endpoint is not responding." >&2
      echo "See $LOGFILE" >&2
      exit 1
    fi
    rm -f "$PIDFILE"
    nohup "$SERVER" \
      --model "$MODEL" \
      --alias "$MODEL_ALIAS" \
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
        echo "$MODEL_ALIAS is ready at http://$HOST:$PORT/v1 (PID $(cat "$PIDFILE"))"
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
      echo "$MODEL_ALIAS is not running."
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
        echo "$MODEL_ALIAS stopped."
        exit 0
      fi
      sleep 1
    done
    echo "LFM3 is still shutting down (PID $pid)."
    ;;
  status)
    if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
      echo "A local model is ready at http://$HOST:$PORT/v1"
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
    echo "Usage: $0 {start|stop|status|logs} [local-model-key]" >&2
    exit 2
    ;;
esac
