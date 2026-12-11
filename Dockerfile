# plamo-lt-bridge: LibreTranslate-compatible API on PLaMo 3 Translate.
#
# The image contains the bridge, llama.cpp and the bench script.  The
# model is NOT in
# the image (size, and the PLaMo Community License): the entrypoint
# downloads it from the official Hugging Face repository on first start
# and keeps it in the /models volume.
FROM python:3.12-slim

ARG LLAMA_VERSION=b13146

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# llama.cpp official binaries, per target architecture.
ARG TARGETARCH
RUN set -e; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
      amd64) asset="llama-${LLAMA_VERSION}-bin-ubuntu-x64.tar.gz" ;; \
      arm64) asset="llama-${LLAMA_VERSION}-bin-ubuntu-arm64.tar.gz" ;; \
      *) echo "unsupported arch: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    mkdir -p /opt/llama; \
    curl -fL --retry 5 -o /tmp/llama.tar.gz \
      "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_VERSION}/${asset}"; \
    tar -xzf /tmp/llama.tar.gz -C /opt/llama --strip-components=1; \
    rm /tmp/llama.tar.gz; \
    # Keep only what llama-server needs.  The rest of the bundle
    # (other tools and their -impl libraries) is about 13 MB and is
    # removed in the same layer so the image actually shrinks.
    cd /opt/llama && rm -f \
      llama llama-batched-bench llama-bench llama-cli llama-completion \
      llama-connect llama-fit-params llama-gemma3-cli llama-gguf-split \
      llama-imatrix llama-llava-cli llama-minicpmv-cli llama-mtmd-cli \
      llama-mtmd-debug llama-perplexity llama-quantize llama-qwen2vl-cli \
      llama-results llama-tokenize llama-tts ggml-rpc-server \
      libllama-batched-bench-impl.so* libllama-bench-impl.so* \
      libllama-cli-impl.so* libllama-completion-impl.so* \
      libllama-fit-params-impl.so* libllama-perplexity-impl.so* \
      libllama-quantize-impl.so* libggml-rpc.so*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY plamo_lt_bridge ./plamo_lt_bridge
COPY bench/bench.py ./bench.py
RUN pip install --no-cache-dir .

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /models

ENV PLAMO_LT_HOST=0.0.0.0 \
    PLAMO_LT_PORT=8080 \
    PLAMO_LT_LLAMA_URL=http://127.0.0.1:18080

EXPOSE 8080
VOLUME ["/models"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
  CMD curl -fs http://127.0.0.1:8080/health || exit 1

ENTRYPOINT ["/entrypoint.sh"]
