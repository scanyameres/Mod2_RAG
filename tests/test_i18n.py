"""Every language has every text, with the same placeholders; every key used exists."""

import re
from pathlib import Path

from rulebook import i18n, settings

SRC = Path(settings.PROJECT_ROOT) / "src" / "rulebook"
# t('area.key') or t("area.key") in Python and templates; keys built at run time are listed
# in the code as full strings too (e.g. error keys of users.AccountError).
USE = re.compile(r"""\bt\(\s*['"]([a-z_]+\.[a-z0-9_]+)['"]""")


def test_all_languages_have_the_same_keys_and_placeholders():
    english = i18n.catalogue("en")
    assert english
    for lang in settings.LANGUAGES:
        texts = i18n.catalogue(lang)
        assert set(texts) == set(english), f"{lang}: missing {set(english) - set(texts)}, extra {set(texts) - set(english)}"
        for key, text in english.items():
            assert i18n.placeholders(texts[key]) == i18n.placeholders(text), f"{lang}: {key}"


def test_every_key_used_in_code_exists():
    english = i18n.catalogue("en")
    used = set()
    for file in list(SRC.rglob("*.py")) + list(SRC.rglob("*.html")) + list(SRC.rglob("*.js")):
        used |= set(USE.findall(file.read_text(encoding="utf-8")))
    missing = sorted(k for k in used if k not in english)
    assert not missing, missing


def test_fallback_to_english_and_placeholders():
    assert i18n.t("common.spent", "ca", spent="$1", limit="$2") == "Gastat $1 de $2"
    assert i18n.t("nonexistent.key", "de") == "nonexistent.key"
