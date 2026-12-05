"""Translation engine: talks to a local llama-server running PLaMo 3 Translate.

The bridge calls the Chat Completions API with ``chat_template_kwargs``
(the form used in the official model card examples).  Long inputs are
split on sentence boundaries so that input + expected output stay inside
the server's context window.
"""
import json
import re
import urllib.request

STOP_TOKENS = ["<|plamo:tag|>", "<|plamo:bos|>"]

# Sentence-ish segments; the delimiter stays attached to its segment so the
# segments can be rejoined with "" after translation.
_SEGMENT_RE = re.compile(r"[^。．.!?！？\n]*[。．.!?！？]+|\n+|[^。．.!?！？\n]+")

# HTML tags are parked behind placeholders while the text is translated.
_TAG_RE = re.compile(r"<[^>]+>")
_PLACEHOLDER = "__PLAMO_TAG_{}__"

# Hashtags are identifiers, not prose: parking them keeps the model
# from translating the tag text (the link target in HTML posts is the
# href, which is parked with the tag; the visible #tag must stay as
# written or the post no longer shows the tag its author chose).
_HASHTAG_RE = re.compile(r"#[\w-]+")
_KEEP_PLACEHOLDER = "__PLAMO_KEEP_{}__"


def _placeholder_re(kind, index):
    """Regex matching a placeholder even when the model inserted
    whitespace into it (observed: '__ PLAMO_TAG_5__')."""
    return re.compile(r"__\s*PLAMO_" + kind + r"_" + str(index) + r"\s*__")


def _leftover_re(kind):
    return re.compile(r"__\s*PLAMO_" + kind + r"_\d+\s*__")


class EngineError(Exception):
    pass


class LlamaClient:
    def __init__(self, base_url, alias, timeout=180):
        self.base_url = base_url.rstrip("/")
        self.alias = alias
        self.timeout = timeout

    def _post(self, path, payload, timeout=None):
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # connection errors, HTTP errors, bad JSON
            raise EngineError(f"llama-server request failed: {e}") from e

    def health(self):
        req = urllib.request.Request(self.base_url + "/health", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                return body.get("status") == "ok"
        except Exception:
            return False

    def tokenize(self, text):
        body = self._post("/tokenize", {"content": text})
        tokens = body.get("tokens")
        if tokens is None:
            raise EngineError("llama-server /tokenize returned no tokens")
        return len(tokens)

    def chat(self, content, source_plamo, target_plamo, max_tokens):
        kwargs = {"target_lang": target_plamo}
        if source_plamo:
            kwargs["source_lang"] = source_plamo
        body = self._post(
            "/v1/chat/completions",
            {
                "model": self.alias,
                "messages": [{"role": "user", "content": content}],
                "chat_template_kwargs": kwargs,
                "temperature": 0,
                "max_tokens": max_tokens,
                "stop": STOP_TOKENS,
            },
        )
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise EngineError(f"unexpected chat response: {e}") from e
        return _clean(text)


def _clean(text):
    for tok in STOP_TOKENS:
        text = text.replace(tok, "")
    return text.strip()


class Translator:
    """Chunking translator on top of LlamaClient.

    ``input_budget`` is the max estimated input tokens per chunk;
    ``context_tokens`` mirrors the server's -c value so input + output
    never overflows it.
    """

    def __init__(self, client, context_tokens=8192, input_budget=2600):
        self.client = client
        self.context_tokens = context_tokens
        self.input_budget = input_budget

    def _max_tokens_for(self, in_tokens):
        room = self.context_tokens - in_tokens - 128
        want = int(in_tokens * 2.5) + 128
        return max(256, min(room, max(512, want)))

    def _translate_chunk(self, text, source_plamo, target_plamo):
        in_tokens = self.client.tokenize(text)
        out = self.client.chat(
            text, source_plamo, target_plamo, self._max_tokens_for(in_tokens)
        )
        return out

    def translate(self, text, source_plamo, target_plamo):
        if not text:
            return text
        keeps = []

        def park_keep(match):
            keeps.append(match.group(0))
            return _KEEP_PLACEHOLDER.format(len(keeps) - 1)

        parked = _HASHTAG_RE.sub(park_keep, text)
        out = self._translate_parked(parked, source_plamo, target_plamo)
        for i, keep in enumerate(keeps):
            out = _placeholder_re("KEEP", i).sub(keep, out)
        # Same policy as for tags: a placeholder the model dropped is
        # not worth a retry; strip any mangled KEEP leftovers.  TAG
        # placeholders belong to translate_html and pass through.
        return _leftover_re("KEEP").sub("", out)

    def _translate_parked(self, text, source_plamo, target_plamo):
        in_tokens = self.client.tokenize(text)
        if in_tokens <= self.input_budget:
            return self._translate_chunk(text, source_plamo, target_plamo)
        # Estimate tokens per character from the whole text, with headroom.
        ratio = (in_tokens / max(1, len(text))) * 1.25
        chunks = []
        buf = ""
        for seg in _SEGMENT_RE.findall(text):
            if buf and (len(buf) + len(seg)) * ratio > self.input_budget:
                chunks.append(buf)
                buf = seg
            else:
                buf += seg
        if buf:
            chunks.append(buf)
        parts = [
            self._translate_chunk(chunk, source_plamo, target_plamo)
            for chunk in chunks
        ]
        return "".join(parts)

    def translate_html(self, html, source_plamo, target_plamo):
        tags = []

        def park(match):
            tags.append(match.group(0))
            return _PLACEHOLDER.format(len(tags) - 1)

        parked = _TAG_RE.sub(park, html)
        translated = self.translate(parked, source_plamo, target_plamo)
        for i, tag in enumerate(tags):
            translated = _placeholder_re("TAG", i).sub(
                lambda _m, tag=tag: tag, translated)
        # A placeholder the model dropped entirely cannot be restored;
        # strip any mangled leftovers rather than leaking them.
        return _leftover_re("TAG").sub("", translated)
