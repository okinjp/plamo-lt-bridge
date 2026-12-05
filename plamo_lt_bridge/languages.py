"""Language table for PLaMo 3 Translate (53 languages).

Codes follow the LibreTranslate spelling (e.g. ``zh-Hans``) because clients
of this bridge speak the LibreTranslate API.  PLaMo's chat template expects
lowercase codes (``zh-hans``); :func:`to_plamo` converts.
"""

# (LibreTranslate-style code, English name) -- order follows the PLaMo model card.
LANGUAGES = [
    ("ja", "Japanese"),
    ("en", "English"),
    ("zh-Hans", "Chinese (Simplified)"),
    ("zh-Hant", "Chinese (Traditional)"),
    ("ko", "Korean"),
    ("ar", "Arabic"),
    ("az", "Azerbaijani"),
    ("be", "Belarusian"),
    ("bg", "Bulgarian"),
    ("bn", "Bengali"),
    ("ca", "Catalan"),
    ("ceb", "Cebuano"),
    ("de", "German"),
    ("es", "Spanish"),
    ("et", "Estonian"),
    ("eu", "Basque"),
    ("fa", "Persian"),
    ("fr", "French"),
    ("gu", "Gujarati"),
    ("he", "Hebrew"),
    ("hi", "Hindi"),
    ("hr", "Croatian"),
    ("hu", "Hungarian"),
    ("hy", "Armenian"),
    ("id", "Indonesian"),
    ("it", "Italian"),
    ("jv", "Javanese"),
    ("ka", "Georgian"),
    ("kk", "Kazakh"),
    ("km", "Khmer"),
    ("lt", "Lithuanian"),
    ("lv", "Latvian"),
    ("ml", "Malayalam"),
    ("mr", "Marathi"),
    ("ms", "Malay"),
    ("my", "Burmese"),
    ("ne", "Nepali"),
    ("nl", "Dutch"),
    ("pa", "Punjabi"),
    ("pl", "Polish"),
    ("ru", "Russian"),
    ("si", "Sinhala"),
    ("sk", "Slovak"),
    ("sl", "Slovenian"),
    ("sr", "Serbian"),
    ("sw", "Swahili"),
    ("ta", "Tamil"),
    ("te", "Telugu"),
    ("th", "Thai"),
    ("tl", "Tagalog"),
    ("ur", "Urdu"),
    ("uz", "Uzbek"),
    ("vi", "Vietnamese"),
]

_BY_LOWER = {code.lower(): code for code, _name in LANGUAGES}
NAMES = dict(LANGUAGES)

# Extra spellings accepted on input, mapped to the canonical code above.
_ALIASES = {
    "zh": "zh-Hans",
    "zh-cn": "zh-Hans",
    "zh-sg": "zh-Hans",
    "zh-tw": "zh-Hant",
    "zh-hk": "zh-Hant",
    "zh-mo": "zh-Hant",
    "jp": "ja",
    "fil": "tl",
}


def normalize(code):
    """Return the canonical LibreTranslate-style code, or None if unknown."""
    if not code:
        return None
    key = code.strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    return _BY_LOWER.get(key)


def to_plamo(code):
    """Convert a canonical code to the spelling PLaMo's template expects."""
    return code.lower()


def languages_payload():
    """The /languages response body: every language can target every other."""
    codes = [code for code, _name in LANGUAGES]
    return [
        {"code": code, "name": name, "targets": list(codes)}
        for code, name in LANGUAGES
    ]
