"""Interface texts in several languages (English, Catalan, German).

Texts live in TOML files, one folder per language and one file per area of the app:
    locales/en/common.toml, locales/ca/common.toml, locales/de/common.toml, locales/en/ask.toml …
Each file is a flat table `key = "text"`; the key used in code is "<file stem>.<key>",
e.g. t("common.save", lang). Placeholders use str.format: "Spent {amount}" → t(..., amount=…).

Adding a language = copying the en folder and translating it, then adding it to
settings.LANGUAGES. tests/test_i18n.py checks that every language has every key with the same
placeholders, and that every key used in code and templates exists.

The chat model is not affected: it answers in the language of the question.
"""

import string
import tomllib
from functools import lru_cache

from rulebook import settings


@lru_cache(maxsize=None)
def catalogue(lang: str) -> dict[str, str]:
    """All texts of one language, keyed "<area>.<key>"."""
    texts: dict[str, str] = {}
    folder = settings.LOCALES_DIR / lang
    for file in sorted(folder.glob("*.toml")):
        with file.open("rb") as f:
            for key, value in tomllib.load(f).items():
                texts[f"{file.stem}.{key}"] = value
    return texts


def t(key: str, lang: str = settings.DEFAULT_LANGUAGE, **values) -> str:
    """The text `key` in `lang` (falls back to English, then to the key itself)."""
    text = catalogue(lang).get(key) or catalogue(settings.DEFAULT_LANGUAGE).get(key) or key
    return text.format(**values) if values else text


def placeholders(text: str) -> set[str]:
    """Names of the {placeholders} in a text."""
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def language_name(lang: str) -> str:
    """English name of a language code, for prompts ("ca" → "Catalan")."""
    return settings.LANGUAGES.get(lang, settings.LANGUAGES[settings.DEFAULT_LANGUAGE])


def reload() -> None:
    """Forget the loaded texts (after editing the files in a running app or in tests)."""
    catalogue.cache_clear()
