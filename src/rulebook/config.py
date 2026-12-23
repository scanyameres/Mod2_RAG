"""Secrets and environment: read once from the environment or from `.env` (git-ignored).

Variables:
- OPENROUTER_API_KEY: model and embedding requests (required to ask; not for tests).
- SESSION_SECRET: signs the login cookie. Without it one is made once and kept in app.db
  (so it survives restarts, and travels with the backup).
- BACKUP_REPO, GITHUB_TOKEN: optional backup of app.db to a private GitHub repository
  ("owner/name"), for hosts whose disk is lost at restart.
"""

import os
import secrets
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()  # Does not override variables already set.

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def api_key() -> str:
    """The OpenRouter key. Raises KeyError with a clear message if it is missing."""
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        raise KeyError("OPENROUTER_API_KEY is not set (environment or .env)")
    return key


@lru_cache
def session_secret() -> str:
    """Secret that signs the session cookie: SESSION_SECRET, else one kept in app.db.

    Read on the first request, never at import: app.db may still have to be restored from the
    backup at start-up, and opening it earlier would create an empty one.
    """
    if os.environ.get("SESSION_SECRET"):
        return os.environ["SESSION_SECRET"]
    from rulebook import db  # here, not at the top: db is not needed for the other variables

    with db.app() as con:
        con.execute("INSERT OR IGNORE INTO secrets (key, value) VALUES ('session', ?)", (secrets.token_hex(32),))
        return con.execute("SELECT value FROM secrets WHERE key='session'").fetchone()[0]


def backup_target() -> tuple[str, str] | None:
    """(repository, token) of the GitHub backup, or None if not configured."""
    repo, token = os.environ.get("BACKUP_REPO", ""), os.environ.get("GITHUB_TOKEN", "")
    return (repo, token) if repo and token else None
