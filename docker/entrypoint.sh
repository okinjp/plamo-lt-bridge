#!/bin/bash
# First start: download the model (resumable) into the /models volume.
# Then run llama-server (internal, port 18080) and the bridge (foreground).
set -e

MODEL_SIZE="${PLAMO_LT_MODEL_SIZE:-0.8b}"
MODEL_QUANT="${PLAMO_LT_MODEL_QUANT:-Q4_K_M}"
MODEL_FILE="/models/plamo-3-translate-${MODEL_SIZE}-${MODEL_QUANT}.gguf"
MODEL_URL="https://huggingface.co/pfnet/plamo-3-translate-${MODEL_SIZE}-GGUF/resolve/main/plamo-3-translate-${MODEL_SIZE}-${MODEL_QUANT}.gguf"

if [ ! -f "$MODEL_FILE" ]; then
  echo "plamo-lt-bridge: downloading model ${MODEL_SIZE} ${MODEL_QUANT} ..."
  tmp="${MODEL_FILE}.part"
  attempt=0
  until [ $attempt -ge 10 ]; do
    if curl -fL -C - --retry 3 -o "$tmp" "$MODEL_URL"; then
      break
    fi
    attempt=$((attempt + 1))
    echo "plamo-lt-bridge: download interrupted, resuming ($attempt/10) ..."
    sleep 3
  done
  mv "$tmp" "$MODEL_FILE"
  echo "plamo-lt-bridge: model ready: $MODEL_FILE"
fi

THREADS="${PLAMO_LT_THREADS:-$(nproc)}"
CTX="${PLAMO_LT_CONTEXT_TOKENS:-8192}"

/opt/llama/llama-server \
  -m "$MODEL_FILE" \
  -c "$CTX" \
  --port 18080 --host 127.0.0.1 \
  --alias plamo-3-translate \
  --jinja --no-prefill-assistant \
  --parallel 1 \
  -t "$THREADS" &
LLAMA_PID=$!

trap 'kill $LLAMA_PID 2>/dev/null || true' EXIT INT TERM

echo "plamo-lt-bridge: waiting for llama-server ..."
attempt=0
until curl -fs http://127.0.0.1:18080/health >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  if [ $attempt -gt 120 ]; then
    echo "plamo-lt-bridge: llama-server did not start" >&2
    exit 1
  fi
  if ! kill -0 $LLAMA_PID 2>/dev/null; then
    echo "plamo-lt-bridge: llama-server exited early" >&2
    exit 1
  fi
  sleep 1
done

echo "plamo-lt-bridge: starting bridge on port ${PLAMO_LT_PORT:-8080}"
plamo-lt-bridge &
BRIDGE_PID=$!

# Exit when either process exits, so the container restarts as a unit.
wait -n $LLAMA_PID $BRIDGE_PID 2>/dev/null || wait $BRIDGE_PID
