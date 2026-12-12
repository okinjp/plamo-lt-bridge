"""Configuration from environment variables (12-factor style).

Names mirror LibreTranslate's own settings where the meaning matches, so
an operator moving from LibreTranslate finds familiar knobs:

  PLAMO_LT_HOST / PLAMO_LT_PORT     bind address (default 0.0.0.0:8080)
  PLAMO_LT_LLAMA_URL                llama-server base URL
  PLAMO_LT_MODEL                    model alias passed to llama-server
  PLAMO_LT_CONTEXT_TOKENS           the server's -c value (default 8192)
  PLAMO_LT_API_KEYS                 comma-separated API keys
  PLAMO_LT_API_KEYS_FILE            JSON file with per-key limits:
                                    {"key": {"char_limit": N, "req_limit": M}}
  PLAMO_LT_REQUIRE_API_KEY          1 = reject keyless requests
  PLAMO_LT_GET_API_KEY_LINK         URL shown in the key-required error
  PLAMO_LT_CHAR_LIMIT               char limit without a key (-1 = none)
  PLAMO_LT_REQ_LIMIT                requests per minute without a key (-1 = none)
  PLAMO_LT_QUEUE_MAX                max queued requests before 503 (default 8)
  PLAMO_LT_TIMEOUT                  per-request timeout seconds (default 180)
  PLAMO_LT_CACHE_TTL                seconds to keep a translation result
                                    for identical repeat requests
                                    (default 0 = off; results are kept in
                                    memory only)
  PLAMO_LT_CACHE_MAX                max cached results (default 1024)
  PLAMO_LT_DEDUP                    merge simultaneous identical requests
                                    into one translation (default on;
                                    0 = off)
  PLAMO_LT_FRONTEND_TIMEOUT         value reported in /frontend/settings
  PLAMO_LT_FASTTEXT_MODEL           path to lid.176.ftz (optional)
  PLAMO_LT_FASTTEXT_BIN             path to the fasttext CLI binary
                                    (optional; CLI detection pool is
                                    used instead of the Python package)
  PLAMO_LT_FASTTEXT_WORKERS         resident CLI processes (default 4,
                                    clamped to 1..32)
"""
import json
import os
from dataclasses import dataclass, field


def _int_env(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _bool_env(name, default=False):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class KeyInfo:
    char_limit: int = -1  # -1 = fall back to the global no-key limit handling
    req_limit: int = -1


def load_keys_file(path):
    """Read a per-key limits JSON file into {key: KeyInfo}."""
    keys = {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    for key, limits in data.items():
        info = KeyInfo()
        if isinstance(limits, dict):
            if "char_limit" in limits:
                info.char_limit = int(limits["char_limit"])
            if "req_limit" in limits:
                info.req_limit = int(limits["req_limit"])
        keys[key] = info
    return keys


@dataclass
class Config:
    host: str = "0.0.0.0"
    port: int = 8080
    llama_url: str = "http://127.0.0.1:8080"
    model: str = "plamo-3-translate"
    context_tokens: int = 8192
    api_keys: dict = field(default_factory=dict)  # key -> KeyInfo (env + file)
    env_keys: dict = field(default_factory=dict)  # keys from PLAMO_LT_API_KEYS only
    api_keys_file: str = ""
    require_api_key: bool = False
    get_api_key_link: str = ""
    char_limit: int = -1
    req_limit: int = -1
    queue_max: int = 8
    timeout: int = 180
    frontend_timeout: int = 500
    keepalive_interval: float = 4.0
    cache_ttl: float = 0.0
    cache_max: int = 1024
    dedup: bool = True

    @classmethod
    def from_env(cls):
        cfg = cls(
            host=os.environ.get("PLAMO_LT_HOST", "0.0.0.0"),
            port=_int_env("PLAMO_LT_PORT", 8080),
            llama_url=os.environ.get("PLAMO_LT_LLAMA_URL", "http://127.0.0.1:8080"),
            model=os.environ.get("PLAMO_LT_MODEL", "plamo-3-translate"),
            context_tokens=_int_env("PLAMO_LT_CONTEXT_TOKENS", 8192),
            require_api_key=_bool_env("PLAMO_LT_REQUIRE_API_KEY"),
            get_api_key_link=os.environ.get("PLAMO_LT_GET_API_KEY_LINK", ""),
            char_limit=_int_env("PLAMO_LT_CHAR_LIMIT", -1),
            req_limit=_int_env("PLAMO_LT_REQ_LIMIT", -1),
            queue_max=_int_env("PLAMO_LT_QUEUE_MAX", 8),
            timeout=_int_env("PLAMO_LT_TIMEOUT", 180),
            frontend_timeout=_int_env("PLAMO_LT_FRONTEND_TIMEOUT", 500),
            keepalive_interval=_float_env("PLAMO_LT_KEEPALIVE_INTERVAL", 4.0),
            cache_ttl=_float_env("PLAMO_LT_CACHE_TTL", 0.0),
            cache_max=_int_env("PLAMO_LT_CACHE_MAX", 1024),
            dedup=_bool_env("PLAMO_LT_DEDUP", True),
        )
        env_keys = {}
        raw = os.environ.get("PLAMO_LT_API_KEYS", "")
        for key in raw.split(","):
            key = key.strip()
            if key:
                env_keys[key] = KeyInfo()
        cfg.env_keys = env_keys
        keys = dict(env_keys)
        keys_file = os.environ.get("PLAMO_LT_API_KEYS_FILE", "")
        cfg.api_keys_file = keys_file
        if keys_file and os.path.exists(keys_file):
            keys.update(load_keys_file(keys_file))
        cfg.api_keys = keys
        return cfg
