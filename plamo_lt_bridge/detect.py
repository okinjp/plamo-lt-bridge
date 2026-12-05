"""Source-language detection for ``source=auto``.

Primary detector is fastText (lid.176) when the operator provides the model
file; it is optional.  Without it, a script/stopword heuristic covers the
writing systems of the 53 supported languages.  Detection never calls the
LLM: a wrong guess here costs one cheap lookup, not an inference.

Returns ``(code, confidence)`` with confidence as a percentage (0-100),
matching LibreTranslate's response shape, or ``None`` when nothing matches.
"""
import os
import re

_fasttext_model = None
_fasttext_failed = False


def _load_fasttext():
    global _fasttext_model, _fasttext_failed
    if _fasttext_model is not None or _fasttext_failed:
        return _fasttext_model
    path = os.environ.get("PLAMO_LT_FASTTEXT_MODEL", "")
    if not path or not os.path.exists(path):
        _fasttext_failed = True
        return None
    try:
        import fasttext  # type: ignore

        _fasttext_model = fasttext.load_model(path)
    except Exception:
        _fasttext_failed = True
        return None
    return _fasttext_model


_cli_failed = False


def _detect_fasttext_cli(sample):
    """CLI path: PLAMO_LT_FASTTEXT_BIN set -> resident helper pool.

    Returns (label, prob) raw, or None to fall through to the Python
    path / heuristic, mirroring the broken-install fallback.
    """
    global _cli_failed
    if _cli_failed:
        return None
    bin_path = os.environ.get("PLAMO_LT_FASTTEXT_BIN", "")
    model_path = os.environ.get("PLAMO_LT_FASTTEXT_MODEL", "")
    if not bin_path or not os.path.exists(bin_path):
        return None
    if not model_path or not os.path.exists(model_path):
        return None
    try:
        from .ftcli import get_pool

        result = get_pool(bin_path, model_path).predict(sample)
    except Exception:
        _cli_failed = True
        return None
    if result is None:
        _cli_failed = True
        return None
    label, prob = result
    return label.replace("__label__", ""), prob


def _detect_fasttext(text):
    sample = " ".join(text.split())[:1000]
    if not sample:
        return None
    cli = _detect_fasttext_cli(sample)
    if cli is not None:
        code, prob = cli
        return _map_fasttext_code(code, prob, sample)
    model = _load_fasttext()
    if model is None:
        return None
    try:
        labels, probs = model.predict(sample, k=1)
    except Exception:
        # A broken fastText install (e.g. numpy 2.x vs fastText 0.9.3)
        # must not break detection: fall back to the heuristic.
        return None
    if not labels:
        return None
    code = labels[0].replace("__label__", "")
    return _map_fasttext_code(code, float(probs[0]), sample)


def _map_fasttext_code(code, prob, text=""):
    # fastText uses its own codes; map the ones that differ from ours.
    mapping = {"zh": "zh-Hans", "zh-cn": "zh-Hans", "zh-tw": "zh-Hant",
               "fil": "tl", "jw": "jv", "nb": "no"}
    code = mapping.get(code.lower(), code)
    from .languages import normalize

    canon = normalize(code)
    if canon is None:
        return None
    if canon == "zh-Hans" and text:
        # lid.176 has a single Chinese label, so Hans/Hant is decided
        # here by the traditional/simplified marker characters, the
        # same evidence the heuristic uses.
        trad = sum(1 for ch in text if ch in _TRADITIONAL_MARKERS)
        simp = sum(1 for ch in text if ch in _SIMPLIFIED_MARKERS)
        if trad > simp:
            canon = "zh-Hant"
    return canon, round(min(1.0, float(prob)) * 100.0, 1)


# --- heuristic fallback -------------------------------------------------

_TRADITIONAL_MARKERS = set("們麼這裡國學東車馬門問間開關愛樂書寫讀聽說話語認識變還進遠運過達麼")
_SIMPLIFIED_MARKERS = set("们么这里国学东车马门问间开关爱乐书写读听说语认识变还进远运过达")

# Cyrillic letters that discriminate between supported languages.
_CYRILLIC_HINTS = [
    ("sr", set("ђЂјЈљЉњЊџЏ")),
    ("be", set("ўЎіІ")),
    ("bg", set("ъЪ")),
    ("kk", set("әӘғҒқҚңҢөӨұҰүҮһҺ")),
    ("ru", set("ыЫэЭёЁ")),
]

# Arabic-script hints: Persian and Urdu have extra letters.
_ARABIC_HINTS = [
    ("ur", set("ٹڈڑےھ")),
    ("fa", set("گچپژ")),
]

# Stopword sets for the Latin-script languages we can tell apart cheaply.
_STOPWORDS = {
    "en": "the of and to in is was that had he for on with as be they i this have from or one had by word but not what all were we when your can said there use an each which she do how their if will up other about out many then them these so some her would make like him into time has look two more write go see number no way could people my than first water been call who oil its now find long down day did get come made may part".split(),
    "es": "el la de que y en un ser se no haber por con su para como estar tener le lo lo como más pero sus le ya o este sí porque esta ser cuando muy sin sobre también me hasta hay donde quien desde todo nos durante todos uno les ni contra otros ese eso ante ellos esto mí antes algunos qué unos yo otro otras otra él tanto esa estos mí antes mucho manera hay donde quien desde todo nos durante".split(),
    "fr": "le la de des un une est dans que qui pour pas plus ce cette aux sur avec sont fait par au du comme tout nous vous ils elle être ont aussi après très chez peut on leur même si pendant contre entre devrait peu aux années bien où".split(),
    "de": "der die das und ist ein eine von den mit sich des auf für ist im dem nicht sich eine als auch es an werden aus er hat dass sie nach wird bei einer um am sind noch wie einem über einen so zum haben nur oder aber vor sich bis mehr durch man war zwischen durch wenn unter".split(),
    "it": "il di che e la per un una con del sono più anche ma come lo gli le si dei da in questo sono stato essere gli anni dopo prima grande casa parte mondo vita".split(),
    "nl": "de het een van ik te dat die in een hij het niet zijn is aan met als voor op aan zijn maar om aan dat zou of de wat een als maar aan om aan hem zijn hoe ook aan tot nog dit aan wie wij zij mijn haar hun dit aan over aan".split(),
    "pl": "i w nie się na z do że to jest o się jak nie ale po się od się tak za się na co się jak nie się na tym tego się dla czy się po się przy się nie tylko się przez się oraz się już się może się też się bardzo się jeszcze się".split(),
    "id": "yang dan di ke dari ini itu dengan untuk tidak pada dalam adalah juga akan oleh karena telah sebagai ada dapat lebih jika atau mereka kami dia bisa bagi setelah saat selama antara pernah sudah semua hanya menjadi melalui setiap".split(),
    "ms": "yang dan di ke dari ini itu dengan untuk tidak pada dalam adalah juga akan oleh kerana telah sebagai ada dapat lebih jika atau mereka kami dia boleh bagi selepas saat selama antara pernah sudah semua hanya menjadi melalui setiap".split(),
    "vi": "của và là trong được một không có người này cho với như đã ở khi đến từ những được các một sự việc năm về sau trước".split(),
    "ca": "el la de que i en un una ser es no haver per amb el seu per com estar tenir el els les com més però els seus ja o aquest sí perquè aquesta quan molt sense sobre també em fins hi ha on qui des de tot nosaltres durant tots un alguns què uns jo altre altres altra ell tant aquesta aquests abans molt manera".split(),
    "eu": "eta da ez bat dira du izan dela ere bere oso gisa hau bere dira egin behar dute zein dute urte baina lehen ondoren arte egin duen".split(),
    "et": "ja on ei see et kui ka oli aga siis oma väga palju juba üks kaks välja pärast rohkem midagi mille peaks kas või endiselt kõige eest vastu alla".split(),
    "lv": "un ir nav ka tas ar šo tiek bija pēc arī tikai ļoti daudz vēl viens divi trīs par no uz kā nekā savu kas vairāk kaut kas būtu varētu kuru".split(),
    "lt": "ir yra ne kad tai su šis buvo po taip pat labai daug dar vienas du trys apie nuo į kaip nieko savo kas daugiau kažkas būtų galėtų kurio".split(),
    "sl": "in je ne da se z v na ki bo po tudi zelo veliko še ena dve tri o od do kot nič svoje ki več nekaj bi lahko katerih".split(),
    "sk": "a je ne že sa z v na ktorý bude po tiež veľmi veľa ešte jeden dva tri o od do ako nič svoje ktorý viac niečo by mohol ktorých".split(),
    "hr": "i je ne da se s u na koji će po također vrlo mnogo još jedan dva tri o od do kao ništa svoje koji više nešto bi mogao kojih".split(),
    "sr": "и је не да се с у на који ће по такође врло много још један два три о од до као ништа своје који више нешто би могао којих".split(),
    "sw": "na ni ya kwa katika wa kuwa kama lakini pia sana zaidi bado moja mbili tatu kuhusu kutoka hadi jinsi hakuna wake ambao zaidi kitu anaweza ambao".split(),
    "az": "və bu bir də ki üçün ilə deyil çox daha hələ bir iki üç haqqında dən qədər necə heç onun hansı çox şey ola bilər hansı".split(),
    "uz": "va bu bir ham ki uchun bilan emas juda ko'p hali bir ikki uch haqida dan gacha qanday hech uning qaysi ko'p narsa bo'lishi mumkin qaysi".split(),
    "tl": "ang ng sa na ay isang mga ito ay hindi rin lang naman kung para mula hanggang paano wala kanyang alin marami bagay maaaring alin".split(),
    "jv": "lan iki ora sing ing kanggo saka iki iku karo ora ana banget luwih isih siji loro telu babagan saka nganti kepiye ora ana kang akeh perkara bisa kang".split(),
}

_WORD_RE = re.compile(r"[a-zà-öø-ÿāăąćĉċčďđēĕėęěĝğġģĥħĩīĭįıĵķĺļľŀłńņňŋōŏőœŕŗřśŝşšţťŧũūŭůűųŵŷźżž]+", re.I)


def _script_of(ch):
    o = ord(ch)
    if 0x3040 <= o <= 0x30FF:
        return "kana"
    if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
        return "han"
    if 0xAC00 <= o <= 0xD7AF:
        return "hangul"
    if 0x0400 <= o <= 0x04FF:
        return "cyrillic"
    if 0x0590 <= o <= 0x05FF:
        return "hebrew"
    if 0x0600 <= o <= 0x06FF or 0x0750 <= o <= 0x077F:
        return "arabic"
    if 0x0900 <= o <= 0x097F:
        return "devanagari"
    if 0x0980 <= o <= 0x09FF:
        return "bengali"
    if 0x0A00 <= o <= 0x0A7F:
        return "gurmukhi"
    if 0x0A80 <= o <= 0x0AFF:
        return "gujarati"
    if 0x0B80 <= o <= 0x0BFF:
        return "tamil"
    if 0x0C00 <= o <= 0x0C7F:
        return "telugu"
    if 0x0D00 <= o <= 0x0D7F:
        return "malayalam"
    if 0x0E00 <= o <= 0x0E7F:
        return "thai"
    if 0x10A0 <= o <= 0x10FF:
        return "georgian"
    if 0x0530 <= o <= 0x058F:
        return "armenian"
    if 0x1780 <= o <= 0x17FF:
        return "khmer"
    if 0x1000 <= o <= 0x109F:
        return "myanmar"
    if 0x0B80 <= o <= 0x0BFF:
        return "tamil"
    if 0x0D80 <= o <= 0x0DFF:
        return "sinhala"
    return "latin" if ch.isalpha() else "other"


def _detect_heuristic(text):
    counts = {}
    for ch in text:
        s = _script_of(ch)
        if s != "other":
            counts[s] = counts.get(s, 0) + 1
    if not counts:
        return None
    script, n = max(counts.items(), key=lambda kv: kv[1])
    total = sum(counts.values())
    share = n / total if total else 0.0

    if script == "kana":
        return "ja", 99.0
    if script == "hangul":
        return "ko", 99.0
    if script == "han":
        # Kana anywhere in a han-majority text means Japanese: Chinese
        # text never contains kana, while Japanese kanji overlap with
        # the traditional-marker set (e.g. 達 in 友達).
        if counts.get("kana"):
            return "ja", 95.0
        trad = sum(1 for ch in text if ch in _TRADITIONAL_MARKERS)
        simp = sum(1 for ch in text if ch in _SIMPLIFIED_MARKERS)
        if trad > simp:
            return "zh-Hant", 90.0
        return "zh-Hans", 90.0
    if script == "hebrew":
        return "he", 95.0
    if script == "thai":
        return "th", 95.0
    if script == "georgian":
        return "ka", 95.0
    if script == "armenian":
        return "hy", 95.0
    if script == "khmer":
        return "km", 95.0
    if script == "myanmar":
        return "my", 95.0
    if script == "devanagari":
        return "hi", 80.0
    if script == "bengali":
        return "bn", 95.0
    if script == "gurmukhi":
        return "pa", 95.0
    if script == "gujarati":
        return "gu", 95.0
    if script == "tamil":
        return "ta", 95.0
    if script == "telugu":
        return "te", 95.0
    if script == "malayalam":
        return "ml", 95.0
    if script == "sinhala":
        return "si", 95.0
    if script == "cyrillic":
        for code, letters in _CYRILLIC_HINTS:
            if any(ch in letters for ch in text):
                return code, 85.0
        return "ru", 75.0
    if script == "arabic":
        for code, letters in _ARABIC_HINTS:
            if any(ch in letters for ch in text):
                return code, 85.0
        return "ar", 75.0
    if script == "latin":
        words = _WORD_RE.findall(text.lower())
        if not words:
            return None
        scores = {}
        for code, stops in _STOPWORDS.items():
            stopset = set(stops)
            hits = sum(1 for w in words if w in stopset)
            if hits:
                scores[code] = hits
        if not scores:
            # Vietnamese is unmistakable by its stacked diacritics.
            if any(ch in "ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ" for ch in text.lower()):
                return "vi", 70.0
            return "en", 40.0
        best, hits = max(scores.items(), key=lambda kv: kv[1])
        conf = min(95.0, 40.0 + 12.0 * hits)
        return best, conf
    return None


_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_URL_STRIP_RE = re.compile(r"https?://\S+|www\.\S+")
_SHORTCODE_STRIP_RE = re.compile(r":[a-zA-Z0-9_+-]+:")


def _detection_sample(text):
    """Text with markup, URLs and emoji shortcodes removed, for
    detection only.

    Callers pass post HTML through unchanged, so the raw string is full
    of Latin tag/attribute/URL characters, and Fediverse prose carries
    Latin emoji shortcodes (:honeymilktea:) on top.  On short posts
    that noise outvotes the actual prose (a two-character Japanese post
    with one link detects as English), so detection runs on the prose
    alone.  Falls back to the raw text when nothing prose-like remains.
    """
    sample = _TAG_STRIP_RE.sub(" ", text)
    sample = _URL_STRIP_RE.sub(" ", sample)
    sample = _SHORTCODE_STRIP_RE.sub(" ", sample)
    if any(ch.isalpha() for ch in sample):
        return sample
    return text


def detect(text):
    """Detect the language of *text*; returns (code, confidence%) or None."""
    if not text or not text.strip():
        return None
    sample = _detection_sample(text)
    result = _detect_fasttext(sample)
    if result is not None:
        return result
    return _detect_heuristic(sample)


def is_translatable(text):
    """LibreTranslate skips texts with no letters at all; mirror that."""
    return any(ch.isalpha() for ch in text)
