"""Settings the admin saves for everyone (table app_settings in app.db).

Defaults of a new conversation (model, passages per search, searches per answer, hybrid
search, corpora switched on), the spending limit per user and whether the guard runs. Unknown or invalid values
fall back to settings.py, so a stale saved value (a removed model) never breaks the app.
"""

import json

from rulebook import db, settings

DEFAULTS = {
    "model": settings.CHAT_MODELS[0],
    "top_k": settings.TOP_K,
    "max_searches": settings.MAX_SEARCHES,
    "hybrid": settings.HYBRID,
    "spending_limit": settings.SPENDING_LIMIT_USD,
    "guard": True,
    "corpora": [],  # Corpora switched on in a new conversation; empty = all of them.
}


def checked(values: dict) -> dict:
    """`values` with every missing or invalid entry replaced by its default."""
    out = dict(DEFAULTS)
    v = values or {}
    if v.get("model") in settings.CHAT_MODELS:
        out["model"] = v["model"]
    for key, low, high in (("top_k", 1, settings.TOP_K_MAX), ("max_searches", 1, settings.MAX_SEARCHES_MAX)):
        try:
            if low <= int(v[key]) <= high:
                out[key] = int(v[key])
        except (KeyError, TypeError, ValueError):
            pass
    for key in ("hybrid", "guard"):
        if isinstance(v.get(key), bool):
            out[key] = v[key]
    if isinstance(v.get("corpora"), list) and all(isinstance(c, str) for c in v["corpora"]):
        out["corpora"] = list(v["corpora"])
    try:
        if float(v["spending_limit"]) >= 0:
            out["spending_limit"] = float(v["spending_limit"])
    except (KeyError, TypeError, ValueError):
        pass
    return out


def load() -> dict:
    with db.app() as con:
        rows = con.execute("SELECT key, value FROM app_settings").fetchall()
    return checked({r["key"]: json.loads(r["value"]) for r in rows})


def save(values: dict) -> dict:
    """Store the checked values and return them."""
    values = checked(values)
    with db.app() as con:
        for key, value in values.items():
            con.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    return values


def reset() -> dict:
    """Back to the code defaults."""
    with db.app() as con:
        con.execute("DELETE FROM app_settings")
    return dict(DEFAULTS)
