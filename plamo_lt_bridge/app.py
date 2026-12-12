"""HTTP layer: a LibreTranslate-compatible API on top of the PLaMo engine.

Response and error shapes follow LibreTranslate itself (checked against
its source and a live instance): errors are ``{"error": "..."}``, missing
parameters and limit violations use its exact message formats, an invalid
API key is a 403, rate limiting is a 429 "Slowdown: ..." and
``detectedLanguage`` is only present when ``source=auto``.
"""
import hashlib
import json
import os
import signal
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import detect as detect_mod
from .config import Config
from .engine import EngineError, LlamaClient, Translator
from .languages import NAMES, languages_payload, normalize, to_plamo


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class RateLimiter:
    """Sliding one-minute window, per identity (API key or client IP)."""

    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, identity, limit):
        if limit is None or limit < 0:
            return True
        now = time.time()
        with self._lock:
            dq = self._hits.setdefault(identity, deque())
            while dq and dq[0] < now - 60:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True


class InferenceGate:
    """Serializes inference (llama-server runs one slot) with a bounded queue."""

    def __init__(self, queue_max):
        self._count_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._waiting = 0
        self._queue_max = queue_max

    def acquire(self):
        with self._count_lock:
            if self._waiting > self._queue_max:
                raise ApiError(503, "Too many requests are queued, please try again later")
            self._waiting += 1
        self._inference_lock.acquire()

    def release(self):
        self._inference_lock.release()
        with self._count_lock:
            self._waiting -= 1

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


class _Flight:
    """One in-progress translation that identical requests can wait on."""

    __slots__ = ("done", "result", "error")

    def __init__(self):
        self.done = threading.Event()
        self.result = None
        self.error = None


class ResultCache:
    """Short-lived result cache plus in-flight request coalescing.

    When many clients ask for the same public post at once, translating
    it once and sharing the result keeps the serial queue free for
    other texts.  Coalescing (dedup) retains nothing after the
    translation finishes.  The TTL cache keeps results in memory for
    a few minutes at most; it is off unless the operator enables it,
    because the bridge cannot tell public text from private text.
    Errors are never cached or shared beyond the waiting requests.
    """

    def __init__(self, ttl, max_entries, dedup):
        self.ttl = max(0.0, ttl)
        self.max_entries = max(1, max_entries)
        self.dedup = dedup
        self._lock = threading.Lock()
        self._entries = OrderedDict()  # key -> (expires_at, result)
        self._flights = {}  # key -> _Flight

    @property
    def enabled(self):
        return self.ttl > 0 or self.dedup

    @staticmethod
    def key(text, source, target, fmt):
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return (source, target, fmt, digest)

    def run(self, key, produce):
        """Return produce()'s result, sharing work for identical keys."""
        if not self.enabled:
            return produce()
        now = time.monotonic()
        with self._lock:
            if self.ttl > 0:
                entry = self._entries.get(key)
                if entry is not None:
                    expires_at, result = entry
                    if expires_at > now:
                        self._entries.move_to_end(key)
                        return result
                    del self._entries[key]
            flight = self._flights.get(key) if self.dedup else None
            if flight is None:
                flight = _Flight()
                if self.dedup:
                    self._flights[key] = flight
                owner = True
            else:
                owner = False
        if not owner:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.result
        try:
            result = produce()
        except BaseException as e:
            flight.error = e
            raise
        else:
            flight.result = result
            if self.ttl > 0:
                with self._lock:
                    self._entries[key] = (time.monotonic() + self.ttl, result)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self.max_entries:
                        self._entries.popitem(last=False)
            return result
        finally:
            if self.dedup:
                with self._lock:
                    if self._flights.get(key) is flight:
                        del self._flights[key]
            flight.done.set()


class Bridge:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.client = LlamaClient(cfg.llama_url, cfg.model, timeout=cfg.timeout)
        self.translator = Translator(self.client, context_tokens=cfg.context_tokens)
        self.limiter = RateLimiter()
        self.gate = InferenceGate(cfg.queue_max)
        self.cache = ResultCache(cfg.cache_ttl, cfg.cache_max, cfg.dedup)
        self._keys_lock = threading.Lock()
        self._keys_mtime = None
        if cfg.api_keys_file:
            try:
                self._keys_mtime = os.path.getmtime(cfg.api_keys_file)
            except OSError:
                self._keys_mtime = None

    def reload_keys(self):
        """Re-read the keys file now, ignoring its mtime.

        Returns the number of keys loaded, or None when no keys file is
        configured or the file could not be read.  Wired to SIGHUP in
        serve(), as a manual fallback for environments where the mtime
        check does not notice a change (network filesystems and the like).
        """
        path = self.cfg.api_keys_file
        if not path:
            return None
        with self._keys_lock:
            try:
                from .config import load_keys_file

                file_keys = load_keys_file(path)
                mtime = os.path.getmtime(path)
            except Exception as e:
                print(f"warning: could not reload keys file: {e}", flush=True)
                return None
            # Rebuild from the env-provided keys plus the file, so keys
            # removed from the file stop working too.
            merged = dict(self.cfg.env_keys)
            merged.update(file_keys)
            self.cfg.api_keys = merged
            self._keys_mtime = mtime
            return len(merged)

    def _maybe_reload_keys(self):
        """Re-read the keys file when it changes, so key issuance and
        per-key limit changes take effect without a restart (the same
        operational shape as LibreTranslate's key database)."""
        path = self.cfg.api_keys_file
        if not path:
            return
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return
        if self._keys_mtime is not None and mtime == self._keys_mtime:
            return
        self.reload_keys()

    # -- access control -------------------------------------------------

    def check_access(self, api_key, client_ip):
        """Returns the KeyInfo for a valid key, or None for keyless access."""
        self._maybe_reload_keys()
        cfg = self.cfg
        # The key system is active when keys exist OR a keys file is
        # configured: an emptied file means "no valid keys", not "open".
        if cfg.api_keys or cfg.api_keys_file:
            if api_key:
                info = cfg.api_keys.get(api_key)
                if info is None:
                    raise ApiError(403, "Invalid API key")
                return info
            if cfg.require_api_key:
                if cfg.get_api_key_link:
                    raise ApiError(
                        400, f"Visit {cfg.get_api_key_link} to get an API key"
                    )
                raise ApiError(
                    400, "Please contact the server operator to get an API key"
                )
            return None
        return None

    def check_rate(self, api_key, key_info, client_ip):
        if key_info is not None and key_info.req_limit >= 0:
            identity, limit = f"key:{api_key}", key_info.req_limit
        else:
            identity, limit = f"ip:{client_ip}", self.cfg.req_limit
        if not self.limiter.allow(identity, limit):
            raise ApiError(429, f"Slowdown: {limit} per 1 minute")

    def char_limit_for(self, key_info):
        if key_info is not None and key_info.char_limit >= 0:
            return key_info.char_limit
        return self.cfg.char_limit

    # -- translation ----------------------------------------------------

    def translate(self, q, source_raw, target_raw, fmt, key_info):
        cfg = self.cfg
        batch = isinstance(q, list)
        texts = q if batch else [q]

        limit = self.char_limit_for(key_info)
        if limit >= 0:
            for t in texts:
                if len(t) > limit:
                    raise ApiError(
                        400,
                        f"Invalid request: request ({len(t)}) exceeds text limit ({limit})",
                    )

        target = normalize(target_raw)
        if target is None:
            raise ApiError(400, f"{target_raw} is not supported")
        if fmt not in ("text", "html"):
            raise ApiError(400, f"{fmt} format is not supported")

        source_auto = source_raw.strip().lower() == "auto"
        results = []
        detected_list = []
        for text in texts:
            if not detect_mod.is_translatable(text):
                results.append(text)
                detected_list.append({"confidence": 0.0, "language": "en"})
                continue
            if source_auto:
                found = detect_mod.detect(text)
                if found is None:
                    source, confidence = "en", 0.0
                else:
                    source, confidence = found
                detected_list.append(
                    {"confidence": float(confidence), "language": source}
                )
            else:
                source = normalize(source_raw)
                if source is None:
                    raise ApiError(400, f"{source_raw} is not supported")
            if source == target:
                results.append(text)
                continue
            results.append(self._translate_cached(text, source, target, fmt))

        result = {"translatedText": results if batch else results[0]}
        if source_auto:
            result["detectedLanguage"] = detected_list if batch else detected_list[0]
        return result

    def _translate_cached(self, text, source, target, fmt):
        def produce():
            with self.gate:
                if fmt == "html":
                    return self.translator.translate_html(
                        text, to_plamo(source), to_plamo(target)
                    )
                return self.translator.translate(
                    text, to_plamo(source), to_plamo(target)
                )

        if not self.cache.enabled:
            return produce()
        key = ResultCache.key(text, source, target, fmt)
        return self.cache.run(key, produce)


def make_handler(bridge: Bridge):
    cfg = bridge.cfg

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep stderr for our own logs
            pass

        # -- plumbing ---------------------------------------------------

        def _send_json(self, status, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _params(self):
            """Merge query string, form body and JSON body (body wins)."""
            params = {}
            query = urllib.parse.urlparse(self.path).query
            for key, values in urllib.parse.parse_qs(query).items():
                params[key] = values[0] if len(values) == 1 else values
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
            if raw and ctype == "application/json":
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    raise ApiError(400, "Invalid JSON format")
                if isinstance(data, dict):
                    params.update(data)
            elif raw and ctype == "application/x-www-form-urlencoded":
                for key, values in urllib.parse.parse_qs(
                    raw.decode("utf-8", errors="replace")
                ).items():
                    params[key] = values[0] if len(values) == 1 else values
            return params

        def _handle(self, func):
            started = time.time()
            try:
                status, obj, note = func()
            except ApiError as e:
                status, obj, note = e.status, {"error": e.message}, ""
            except EngineError as e:
                status, obj, note = 500, {"error": str(e)}, ""
            except Exception as e:  # last-resort guard
                status, obj, note = 500, {"error": f"Internal error: {e}"}, ""
            self._send_json(status, obj)
            ms = int((time.time() - started) * 1000)
            print(
                f"{self.command} {urllib.parse.urlparse(self.path).path} "
                f"-> {status} {ms}ms {note}",
                flush=True,
            )

        def _handle_slow_ok(self, func):
            """Like _handle, but a slow request keeps the client alive.

            Some clients (Mastodon's HTTP layer) give up when no bytes
            arrive for ~10 seconds, while a translation can take much
            longer.  If the result is not ready within the keepalive
            interval, the response switches to chunked streaming and
            sends a single space every interval until it is: leading
            whitespace is legal JSON, so parsers (jq, Oj, Python, ...)
            read the final body unchanged.  Fast results - including
            every validation error - keep the normal buffered response
            and its real status code; only a slow *failure* degrades to
            a 200 with an error body, which clients already treat as a
            failed translation.
            """
            started = time.time()
            box = {}

            def run():
                try:
                    box["result"] = func()
                except ApiError as e:
                    box["result"] = (e.status, {"error": e.message}, "")
                except EngineError as e:
                    box["result"] = (500, {"error": str(e)}, "")
                except Exception as e:  # last-resort guard
                    box["result"] = (500, {"error": f"Internal error: {e}"}, "")

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            interval = max(0.5, cfg.keepalive_interval)
            worker.join(interval)
            if not worker.is_alive():
                status, obj, note = box["result"]
                self._send_json(status, obj)
            else:
                status, obj, note = self._stream_result(worker, box, interval)
            ms = int((time.time() - started) * 1000)
            print(
                f"{self.command} {urllib.parse.urlparse(self.path).path} "
                f"-> {status} {ms}ms {note}",
                flush=True,
            )

        def _stream_result(self, worker, box, interval):
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                while worker.is_alive():
                    self.wfile.write(b"1\r\n \r\n")
                    self.wfile.flush()
                    worker.join(interval)
            except (BrokenPipeError, ConnectionResetError):
                return 0, {}, "client disconnected"
            status, obj, note = box["result"]
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            try:
                self.wfile.write(b"%x\r\n" % len(body))
                self.wfile.write(body + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return 0, {}, "client disconnected"
            return status, obj, note

        # -- routes -----------------------------------------------------

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/languages":
                self._handle(lambda: (200, languages_payload(), ""))
            elif path == "/frontend/settings":
                self._handle(lambda: (200, self._settings(), ""))
            elif path == "/health":
                self._handle(self._health)
            else:
                self._handle(lambda: (_ for _ in ()).throw(ApiError(404, "Not found")))

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/translate":
                if cfg.keepalive_interval > 0:
                    self._handle_slow_ok(self._translate)
                else:
                    self._handle(self._translate)
            elif path == "/detect":
                self._handle(self._detect)
            elif path == "/suggest":
                self._handle(
                    lambda: (_ for _ in ()).throw(
                        ApiError(403, "Suggestions are disabled on this server.")
                    )
                )
            elif path == "/translate_file":
                self._handle(
                    lambda: (_ for _ in ()).throw(
                        ApiError(400, "File translation is not supported on this server")
                    )
                )
            else:
                self._handle(lambda: (_ for _ in ()).throw(ApiError(404, "Not found")))

        # -- handlers ---------------------------------------------------

        def _settings(self):
            return {
                "apiKeys": bool(cfg.api_keys or cfg.api_keys_file),
                "charLimit": cfg.char_limit,
                "filesTranslation": False,
                "frontendTimeout": cfg.frontend_timeout,
                "keyRequired": cfg.require_api_key,
                "language": {
                    "source": {"code": "auto", "name": "Auto Detect"},
                    "target": {"code": "en", "name": NAMES["en"]},
                },
                "suggestions": False,
                "supportedFilesFormat": [],
            }

        def _health(self):
            if bridge.client.health():
                return 200, {"status": "ok"}, ""
            return 503, {"status": "unavailable"}, ""

        def _access(self, params):
            api_key = params.get("api_key")
            if isinstance(api_key, list):
                api_key = api_key[0] if api_key else None
            key_info = bridge.check_access(api_key, self.client_address[0])
            bridge.check_rate(api_key, key_info, self.client_address[0])
            return api_key, key_info

        def _translate(self):
            params = self._params()
            _key, key_info = self._access(params)
            q = params.get("q")
            if q is None:
                raise ApiError(400, "Invalid request: missing q parameter")
            source = params.get("source")
            if source is None:
                raise ApiError(400, "Invalid request: missing source parameter")
            target = params.get("target")
            if target is None:
                raise ApiError(400, "Invalid request: missing target parameter")
            fmt = params.get("format") or "text"
            alternatives = params.get("alternatives", 0)
            try:
                alternatives = int(alternatives)
            except (TypeError, ValueError):
                raise ApiError(
                    400, "Invalid request: alternatives parameter is not a number"
                )
            result = bridge.translate(q, str(source), str(target), str(fmt), key_info)
            if alternatives > 0:
                result["alternatives"] = (
                    [[] for _ in q] if isinstance(q, list) else []
                )
            chars = sum(len(t) for t in (q if isinstance(q, list) else [q]))
            return 200, result, f"{source}->{target} {chars}ch"

        def _detect(self):
            params = self._params()
            self._access(params)
            q = params.get("q")
            if q is None:
                raise ApiError(400, "Invalid request: missing q parameter")
            text = q[0] if isinstance(q, list) else q
            found = detect_mod.detect(str(text))
            if found is None:
                return 200, [{"confidence": 0.0, "language": "en"}], ""
            code, confidence = found
            return 200, [{"confidence": float(confidence), "language": code}], ""

    return Handler


def serve(cfg: Config):
    bridge = Bridge(cfg)
    server = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(bridge))

    if hasattr(signal, "SIGHUP"):

        def _on_sighup(_signum, _frame):
            count = bridge.reload_keys()
            if count is not None:
                print(f"SIGHUP: reloaded API keys ({count} keys)", flush=True)

        signal.signal(signal.SIGHUP, _on_sighup)

    print(
        f"plamo-lt-bridge listening on {cfg.host}:{cfg.port}, "
        f"llama at {cfg.llama_url}",
        flush=True,
    )
    server.serve_forever()
