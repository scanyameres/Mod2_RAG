"""The cost ledger: every paid request, written once, summed when needed.

One row per model or embedding request (table `ledger` in app.db). Two accounts:
- "user": what a person spent (answers, project analyses); counts against their spending limit;
- "library": what adding documents cost (paid by the admin, never charged to a user).

Cost of a request: the cost the provider reported, else tokens × the model's price from the
OpenRouter models endpoint (kept for a day; a failed fetch is not retried for ten minutes, so
an unreachable endpoint never slows every request), else None ("unpriced").
"""

import threading
import time
from datetime import datetime, timezone

import httpx

from rulebook import db, settings
from rulebook.llm import Usage

MODELS_ENDPOINT = "https://openrouter.ai/api/v1/models"


PRICES_KEPT_SECONDS = 24 * 3600
PRICES_RETRY_SECONDS = 600
# Tokens of a typical answer (a few searches, each round re-sending the conversation), measured
# on the library: about 60k in and 2k out. Only for the "≈ per answer" hint next to each model.
TYPICAL_ANSWER_TOKENS = (60_000, 2_000)

_cache: dict = {"prices": {}, "until": 0.0}
_lock = threading.Lock()


def _prices() -> dict[str, tuple[float, float]]:
    """Model id → (USD per input token, USD per output token); {} if the endpoint is unreachable."""
    with _lock:
        if time.monotonic() < _cache["until"]:
            return _cache["prices"]
        try:
            response = httpx.get(MODELS_ENDPOINT, timeout=15)
            response.raise_for_status()
            prices = {m["id"]: (float(m["pricing"]["prompt"]), float(m["pricing"]["completion"]))
                      for m in response.json()["data"]}
            _cache.update(prices=prices, until=time.monotonic() + PRICES_KEPT_SECONDS)
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            _cache["until"] = time.monotonic() + PRICES_RETRY_SECONDS
        return _cache["prices"]


def load_prices_in_background() -> None:
    """Fetch the price list without making anybody wait (called at start-up)."""
    threading.Thread(target=_prices, daemon=True).start()


def cached_price(model: str) -> tuple[float, float] | None:
    """(USD per input token, per output token) from prices already fetched; never waits."""
    return _cache["prices"].get(model)


def answer_estimate(model: str) -> float | None:
    """Rough cost of a typical answer with this model, from prices already fetched (never waits)."""
    p = _cache["prices"].get(model)
    if not p:
        return None
    return TYPICAL_ANSWER_TOKENS[0] * p[0] + TYPICAL_ANSWER_TOKENS[1] * p[1]


def price(usage: Usage) -> float | None:
    """Cost in USD of one request (reported, else estimated, else None)."""
    if usage.cost is not None:
        return usage.cost
    if usage.model == settings.EMBEDDING_MODEL:
        return usage.input_tokens * settings.EMBEDDING_PRICE_PER_MILLION_TOKENS / 1_000_000
    try:
        p_in, p_out = _prices()[usage.model]
    except KeyError:
        return None
    return usage.input_tokens * p_in + usage.output_tokens * p_out


def record(
    usage: Usage,
    *,
    owner_id: int | None = None,
    session_id: str | None = None,
    account: str = "user",
    run_id: str | None = None,
    conversation_id: int | None = None,
    project_id: int | None = None,
) -> float | None:
    """Write one request to the ledger and return its cost."""
    cost = price(usage)
    with db.app() as con:
        con.execute(
            "INSERT INTO ledger (owner_id, session_id, account, model, input_tokens, output_tokens, cost,"
            " run_id, conversation_id, project_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (owner_id, session_id, account, usage.model, usage.input_tokens, usage.output_tokens, cost,
             run_id, conversation_id, project_id, datetime.now(timezone.utc).isoformat()),
        )
    return cost


def spent(owner_id: int | None, session_id: str | None) -> float:
    """What a person spent in total (account "user"): by user id if logged in, else by session."""
    with db.app() as con:
        if owner_id is not None:
            row = con.execute("SELECT SUM(cost) FROM ledger WHERE account='user' AND owner_id=?", (owner_id,)).fetchone()
        else:
            row = con.execute("SELECT SUM(cost) FROM ledger WHERE account='user' AND session_id=? AND owner_id IS NULL", (session_id,)).fetchone()
    return float(row[0] or 0.0)


def by_model(where: str, params: tuple) -> list[dict]:
    """Totals per model for the rows matching `where` (e.g. "conversation_id=?")."""
    with db.app() as con:
        rows = con.execute(
            f"SELECT model, COUNT(*) AS requests, SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,"
            f" SUM(cost) AS cost, SUM(cost IS NULL) AS unpriced FROM ledger WHERE {where} GROUP BY model ORDER BY cost DESC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def format_usd(value: float | None) -> str:
    """$0.00123 → "$0.00123"; cents and above with two decimals."""
    if value is None:
        return "–"
    return f"${value:.2f}" if value >= 0.1 else f"${value:.5f}"
