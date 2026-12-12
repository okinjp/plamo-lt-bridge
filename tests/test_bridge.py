"""Unit tests for plamo-lt-bridge.

The llama-server is replaced with a stub, so these run anywhere:
    python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import threading
import unittest
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from plamo_lt_bridge import detect as detect_mod
from plamo_lt_bridge.app import Bridge, make_handler
from plamo_lt_bridge.config import Config, KeyInfo
from plamo_lt_bridge.languages import normalize


class FakeTranslator:
    """Echo-style translator: wraps text with the target language code."""

    def translate(self, text, source, target):
        return f"[{target}]{text}[/{target}]"

    def translate_html(self, text, source, target):
        # Reuse the real placeholder machinery against the fake chunk path.
        from plamo_lt_bridge.engine import Translator

        class FakeClient:
            def tokenize(self, t):
                return max(1, len(t) // 2)

            def chat(self, content, s, t, max_tokens):
                return f"[{t}]{content}[/{t}]"

        real = Translator(FakeClient())
        return real.translate_html(text, source, target)


class FakeClient:
    def health(self):
        return True


def start_server(cfg, translator=None):
    bridge = Bridge.__new__(Bridge)
    bridge.cfg = cfg
    bridge.client = FakeClient()
    bridge.translator = translator or FakeTranslator()
    from plamo_lt_bridge.app import InferenceGate, RateLimiter, ResultCache

    bridge.limiter = RateLimiter()
    bridge.gate = InferenceGate(cfg.queue_max)
    bridge.cache = ResultCache(cfg.cache_ttl, cfg.cache_max, cfg.dedup)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(bridge))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def call(port, method, path, payload=None, headers=None):
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


class BridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = Config()
        cfg.char_limit = 10
        cfg.api_keys = {"goodkey": KeyInfo(char_limit=10000, req_limit=-1)}
        cls.server, cls.port = start_server(cfg)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_languages(self):
        status, body = call(self.port, "GET", "/languages")
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 53)
        codes = [entry["code"] for entry in body]
        self.assertIn("zh-Hans", codes)
        self.assertIn("zh-Hant", codes)

    def test_settings(self):
        status, body = call(self.port, "GET", "/frontend/settings")
        self.assertEqual(status, 200)
        self.assertFalse(body["filesTranslation"])
        self.assertEqual(body["supportedFilesFormat"], [])
        self.assertTrue(body["apiKeys"])

    def test_missing_param(self):
        status, body = call(self.port, "POST", "/translate", {"source": "ja"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "Invalid request: missing q parameter")

    def test_char_limit_no_key(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {"q": "これは10文字を超える文章です", "source": "ja", "target": "en"},
        )
        self.assertEqual(status, 400)
        self.assertIn("exceeds text limit (10)", body["error"])

    def test_invalid_key(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {"q": "hi", "source": "en", "target": "ja", "api_key": "nope"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "Invalid API key")

    def test_key_bypasses_limit_with_own_limit(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {
                "q": "これは10文字を超える文章です",
                "source": "ja",
                "target": "en",
                "api_key": "goodkey",
            },
        )
        self.assertEqual(status, 200)
        self.assertIn("[en]", body["translatedText"])

    def test_unsupported_language(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {"q": "hi", "source": "xx", "target": "en", "api_key": "goodkey"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "xx is not supported")

    def test_auto_detect_adds_detected_language(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {
                "q": "これはテストです",
                "source": "auto",
                "target": "en",
                "api_key": "goodkey",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["detectedLanguage"]["language"], "ja")

    def test_batch(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {
                "q": ["おはよう", "ありがとう"],
                "source": "ja",
                "target": "en",
                "api_key": "goodkey",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["translatedText"]), 2)

    def test_non_translatable_passthrough(self):
        status, body = call(
            self.port,
            "POST",
            "/translate",
            {"q": "12345", "source": "auto", "target": "ja", "api_key": "goodkey"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["translatedText"], "12345")
        self.assertEqual(body["detectedLanguage"]["confidence"], 0.0)


class KeepaliveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import time as _time

        class SlowTranslator(FakeTranslator):
            def translate(self, text, source, target):
                _time.sleep(1.2)
                return super().translate(text, source, target)

        cfg = Config()
        cfg.keepalive_interval = 0.2
        cls.server, cls.port = start_server(cfg, SlowTranslator())

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_slow_response_streams_whitespace_then_json(self):
        import http.client
        import time as _time

        body = json.dumps(
            {"q": "hello", "source": "en", "target": "ja", "format": "text"})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        started = _time.time()
        conn.request("POST", "/translate", body,
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Transfer-Encoding"), "chunked")
        first = resp.read(1)
        first_byte_at = _time.time() - started
        self.assertEqual(first, b" ")
        # The first byte arrives long before the 1.2s translation ends.
        self.assertLess(first_byte_at, 1.0)
        rest = resp.read()
        total = _time.time() - started
        self.assertGreaterEqual(total, 1.2)
        parsed = json.loads(first + rest)  # leading whitespace is legal
        self.assertEqual(parsed["translatedText"], "[ja]hello[/ja]")
        conn.close()


class KeysFileTest(unittest.TestCase):
    def test_empty_keys_file_still_rejects_unknown_keys(self):
        import tempfile

        from plamo_lt_bridge.app import ApiError, Bridge

        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            fh.write("{}")
            path = fh.name
        cfg = Config()
        cfg.api_keys_file = path
        bridge = Bridge.__new__(Bridge)
        bridge.cfg = cfg
        bridge._keys_lock = threading.Lock()
        bridge._keys_mtime = None
        with self.assertRaises(ApiError) as ctx:
            bridge.check_access("somekey", "127.0.0.1")
        self.assertEqual(ctx.exception.status, 403)

    def test_keygen_appends_and_bridge_picks_it_up(self):
        import tempfile

        from plamo_lt_bridge.__main__ import _keygen
        from plamo_lt_bridge.app import Bridge

        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            fh.write("{}")
            path = fh.name
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = _keygen(["--keys-file", path, "--char-limit", "1234"])
        self.assertEqual(rc, 0)
        key = buf.getvalue().strip().splitlines()[-1]
        cfg = Config()
        cfg.api_keys_file = path
        from plamo_lt_bridge.config import load_keys_file

        cfg.api_keys = load_keys_file(path)
        bridge = Bridge.__new__(Bridge)
        bridge.cfg = cfg
        bridge._keys_lock = threading.Lock()
        bridge._keys_mtime = None
        info = bridge.check_access(key, "127.0.0.1")
        self.assertIsNotNone(info)
        self.assertEqual(info.char_limit, 1234)


class ReloadTest(unittest.TestCase):
    def test_forced_reload_ignores_mtime(self):
        import tempfile

        from plamo_lt_bridge.app import ApiError, Bridge

        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            fh.write('{"keyone": {"char_limit": 100}}')
            path = fh.name
        cfg = Config()
        cfg.api_keys_file = path
        from plamo_lt_bridge.config import load_keys_file

        cfg.api_keys = load_keys_file(path)
        bridge = Bridge.__new__(Bridge)
        bridge.cfg = cfg
        bridge._keys_lock = threading.Lock()
        bridge._keys_mtime = None
        bridge._maybe_reload_keys()
        self.assertIn("keyone", cfg.api_keys)

        # Replace the contents but restore the old mtime: the automatic
        # check must miss it, the forced reload must not.
        st = os.stat(path)
        with open(path, "w") as fh:
            fh.write('{"keytwo": {"char_limit": 200}}')
        os.utime(path, (st.st_atime, st.st_mtime))
        bridge._maybe_reload_keys()
        self.assertNotIn("keytwo", cfg.api_keys)
        count = bridge.reload_keys()
        self.assertEqual(count, 1)
        self.assertIn("keytwo", cfg.api_keys)
        self.assertNotIn("keyone", cfg.api_keys)


class KeyImportTest(unittest.TestCase):
    def _make_db(self, rows, with_char_limit=True):
        import sqlite3
        import tempfile

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        if with_char_limit:
            conn.execute(
                'CREATE TABLE api_keys ("api_key" TEXT NOT NULL,'
                ' "req_limit" INTEGER NOT NULL,'
                ' "char_limit" INTEGER DEFAULT NULL,'
                ' PRIMARY KEY("api_key"))')
            conn.executemany("INSERT INTO api_keys VALUES (?, ?, ?)", rows)
        else:
            conn.execute(
                'CREATE TABLE api_keys ("api_key" TEXT NOT NULL,'
                ' "req_limit" INTEGER NOT NULL, PRIMARY KEY("api_key"))')
            conn.executemany("INSERT INTO api_keys VALUES (?, ?)", rows)
        conn.commit()
        conn.close()
        return path

    def test_import_current_schema(self):
        from plamo_lt_bridge.__main__ import read_libretranslate_keys

        path = self._make_db([
            ("key-full", 60, 10000),
            ("key-nolimits", 0, None),
            ("key-reqonly", 30, None),
        ])
        got = read_libretranslate_keys(path)
        self.assertEqual(got["key-full"],
                         {"req_limit": 60, "char_limit": 10000})
        self.assertEqual(got["key-nolimits"], {})
        self.assertEqual(got["key-reqonly"], {"req_limit": 30})

    def test_import_legacy_schema_without_char_limit(self):
        from plamo_lt_bridge.__main__ import read_libretranslate_keys

        path = self._make_db([("old-key", 45)], with_char_limit=False)
        self.assertEqual(read_libretranslate_keys(path),
                         {"old-key": {"req_limit": 45}})

    def test_import_missing_table(self):
        import sqlite3
        import tempfile

        from plamo_lt_bridge.__main__ import read_libretranslate_keys

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        sqlite3.connect(path).close()
        with self.assertRaises(ValueError):
            read_libretranslate_keys(path)


class DetectCjkTest(unittest.TestCase):
    def test_kanji_heavy_japanese_with_tomodachi(self):
        # 達 is a traditional-Chinese marker, but the kana in the text
        # make it Japanese (regression: this returned zh-Hant).
        from plamo_lt_bridge.detect import detect

        code, _ = detect("今日はいい天気ですね。明日は友達と海に行く予定です。")
        self.assertEqual(code, "ja")

    def test_traditional_chinese(self):
        from plamo_lt_bridge.detect import detect

        code, _ = detect("我們的朋友已經到達了")
        self.assertEqual(code, "zh-Hant")

    def test_simplified_chinese(self):
        from plamo_lt_bridge.detect import detect

        code, _ = detect("我们的朋友已经到达了")
        self.assertEqual(code, "zh-Hans")


class DetectFasttextFallbackTest(unittest.TestCase):
    def test_broken_fasttext_falls_back_to_heuristic(self):
        from plamo_lt_bridge import detect as d

        class BrokenModel:
            def predict(self, sample, k=1):
                raise ValueError("numpy copy error")

        original = d._load_fasttext
        d._load_fasttext = lambda: BrokenModel()
        try:
            code, _ = d.detect("今日はいい天気ですね。明日は友達と海に行く予定です。")
        finally:
            d._load_fasttext = original
        self.assertEqual(code, "ja")


class HashtagProtectionTest(unittest.TestCase):
    def _translator(self):
        from plamo_lt_bridge.engine import Translator

        class StubClient:
            def tokenize(self, text):
                return max(1, len(text) // 4)

            def chat(self, text, source, target, max_tokens):
                # Simulates a model that translates every 猫 it sees,
                # including the one inside a hashtag.
                return text.replace("猫", "CAT")

        return Translator(StubClient())

    def test_hashtag_survives_translation(self):
        out = self._translator().translate(
            "猫が好きです #猫", "ja", "en")
        self.assertEqual(out, "CATが好きです #猫")

    def test_whitespace_mangled_placeholder_is_restored(self):
        from plamo_lt_bridge.engine import Translator

        class ManglingClient:
            def tokenize(self, text):
                return max(1, len(text) // 4)

            def chat(self, text, source, target, max_tokens):
                # Simulates the model inserting a space into the last
                # placeholder (observed with a real model output).
                return text.replace("__PLAMO_TAG_2__", "__ PLAMO_TAG_2__")

        out = Translator(ManglingClient()).translate_html(
            "<p>猫の写真</p>", "ja", "en")
        self.assertEqual(out, "<p>猫の写真</p>")

    def test_hashtag_survives_in_html(self):
        out = self._translator().translate_html(
            '<p>猫の写真 <a href="https://example.com/tags/neko">#猫</a></p>',
            "ja", "en")
        self.assertIn("#猫", out)
        self.assertIn("CATの写真", out)
        self.assertIn('href="https://example.com/tags/neko"', out)


class DetectMarkupTest(unittest.TestCase):
    def test_short_post_with_link_detects_prose_language(self):
        from plamo_lt_bridge.detect import detect

        html = ('<p><a href="https://example.com/only">'
                "https://example.com/only</a> 見て</p>")
        result = detect(html)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "ja")

    def test_bare_url_does_not_outvote_prose(self):
        from plamo_lt_bridge.detect import detect

        result = detect("見て https://example.com/only")
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "ja")

    def test_emoji_shortcodes_do_not_outvote_prose(self):
        from plamo_lt_bridge.detect import detect

        result = detect("見て :honeymilktea: :blobcat_happy: :pudding:")
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "ja")


class DetectTest(unittest.TestCase):
    def test_japanese(self):
        self.assertEqual(detect_mod.detect("今日はいい天気ですね")[0], "ja")

    def test_korean(self):
        self.assertEqual(detect_mod.detect("안녕하세요, 오늘은 좋은 날씨입니다")[0], "ko")

    def test_traditional_chinese(self):
        self.assertEqual(
            detect_mod.detect("這是我們的學習計畫，謝謝你們")[0], "zh-Hant"
        )

    def test_french(self):
        self.assertEqual(
            detect_mod.detect("Bonjour, ceci est un test pour la détection")[0], "fr"
        )

    def test_russian(self):
        self.assertEqual(
            detect_mod.detect("Это небольшой тест для определения языка")[0], "ru"
        )


class CountingTranslator(FakeTranslator):
    def __init__(self):
        self.calls = 0
        self._lock = threading.Lock()
        self.block = None  # optional Event: translate waits for it
        self.fail_next = False

    def translate(self, text, source, target):
        with self._lock:
            self.calls += 1
            fail = self.fail_next
            self.fail_next = False
        if self.block is not None:
            self.block.wait(10)
        if fail:
            from plamo_lt_bridge.engine import EngineError

            raise EngineError("boom")
        return super().translate(text, source, target)


class CacheTest(unittest.TestCase):
    def run_server(self, cfg, translator):
        server, port = start_server(cfg, translator)
        self.addCleanup(server.shutdown)
        return port

    def translate(self, port, q="こんにちは世界", target="en"):
        return call(
            port,
            "POST",
            "/translate",
            {"q": q, "source": "ja", "target": target},
        )

    def test_cache_hit_skips_translation(self):
        translator = CountingTranslator()
        cfg = Config()
        cfg.cache_ttl = 60
        port = self.run_server(cfg, translator)
        self.assertEqual(self.translate(port)[0], 200)
        self.assertEqual(self.translate(port)[0], 200)
        self.assertEqual(translator.calls, 1)
        # A different target is a different entry.
        self.assertEqual(self.translate(port, target="ko")[0], 200)
        self.assertEqual(translator.calls, 2)

    def test_cache_off_by_default(self):
        translator = CountingTranslator()
        port = self.run_server(Config(), translator)
        self.translate(port)
        self.translate(port)
        self.assertEqual(translator.calls, 2)

    def test_cache_expires(self):
        translator = CountingTranslator()
        cfg = Config()
        cfg.cache_ttl = 0.2
        port = self.run_server(cfg, translator)
        self.translate(port)
        import time

        time.sleep(0.3)
        self.translate(port)
        self.assertEqual(translator.calls, 2)

    def test_errors_are_not_cached(self):
        translator = CountingTranslator()
        translator.fail_next = True
        cfg = Config()
        cfg.cache_ttl = 60
        port = self.run_server(cfg, translator)
        self.assertEqual(self.translate(port)[0], 500)
        self.assertEqual(self.translate(port)[0], 200)
        self.assertEqual(translator.calls, 2)

    def test_dedup_coalesces_concurrent_requests(self):
        translator = CountingTranslator()
        translator.block = threading.Event()
        port = self.run_server(Config(), translator)  # dedup on, cache off
        results = []

        def ask():
            results.append(self.translate(port))

        threads = [threading.Thread(target=ask) for _ in range(4)]
        for t in threads:
            t.start()
        import time

        time.sleep(0.5)  # let all four arrive while the first translates
        translator.block.set()
        for t in threads:
            t.join(10)
        self.assertEqual([r[0] for r in results], [200] * 4)
        self.assertEqual(translator.calls, 1)

    def test_dedup_can_be_disabled(self):
        translator = CountingTranslator()
        translator.block = threading.Event()
        cfg = Config()
        cfg.dedup = False
        port = self.run_server(cfg, translator)
        results = []

        def ask():
            results.append(self.translate(port))

        threads = [threading.Thread(target=ask) for _ in range(2)]
        for t in threads:
            t.start()
        import time

        time.sleep(0.5)
        translator.block.set()
        for t in threads:
            t.join(10)
        self.assertEqual([r[0] for r in results], [200] * 2)
        self.assertEqual(translator.calls, 2)


class LanguageCodeTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("zh-hans"), "zh-Hans")
        self.assertEqual(normalize("ZH-HANT"), "zh-Hant")
        self.assertEqual(normalize("zh"), "zh-Hans")
        self.assertEqual(normalize("zh-TW"), "zh-Hant")
        self.assertIsNone(normalize("xx"))


if __name__ == "__main__":
    unittest.main()
