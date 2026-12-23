"""Housekeeping of app.db, so it stays small on a free host with little disk.

- Events of finished runs are only needed while a page follows the run; the results are stored
  elsewhere (messages, decisions). They are deleted `RUN_EVENTS_DAYS` after the run ended.
- Work done without an account belongs to a browser session whose cookie lasts
  `settings.SESSION_DAYS`. Once nothing of that session changed for longer, nobody can reach it
  any more: its projects and conversations are deleted. The cost ledger is kept (it is the
  admin's record of what was spent).

Runs at start-up and then once a day, in a daemon thread.
"""

import threading
import time
from datetime import datetime, timedelta, timezone

from rulebook import db, settings

RUN_EVENTS_DAYS = 2
EVERY_SECONDS = 24 * 3600
_started = False


def _before(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def clean() -> dict:
    """Delete what nobody can use any more; returns the number of rows deleted per kind."""
    events_cutoff = _before(RUN_EVENTS_DAYS)
    session_cutoff = _before(settings.SESSION_DAYS + 1)
    with db.app() as con:
        events = con.execute(
            "DELETE FROM run_events WHERE run_id IN (SELECT id FROM runs WHERE status != 'running'"
            " AND COALESCE(finished_at, created_at) < ?)", (events_cutoff,)).rowcount
        # A session is stale when none of its projects or conversations changed recently.
        # (NULLs left out of the list: "x NOT IN (…, NULL)" is never true.)
        active = ("SELECT session_id FROM projects WHERE session_id IS NOT NULL AND updated_at >= ?"
                  " UNION SELECT session_id FROM conversations WHERE session_id IS NOT NULL AND updated_at >= ?")
        conversations = con.execute(
            f"DELETE FROM conversations WHERE owner_id IS NULL AND session_id NOT IN ({active})",
            (session_cutoff, session_cutoff)).rowcount
        projects = con.execute(
            f"DELETE FROM projects WHERE owner_id IS NULL AND session_id NOT IN ({active})",
            (session_cutoff, session_cutoff)).rowcount
    return {"run_events": events, "conversations": conversations, "projects": projects}


def start() -> None:
    """Clean now and then once a day (daemon thread; errors are printed and retried next time)."""
    global _started
    if _started:
        return
    _started = True

    def loop() -> None:
        while True:
            try:
                clean()
            except Exception as error:  # noqa: BLE001 — never stop the app for housekeeping
                print(f"Housekeeping failed: {error}")
            time.sleep(EVERY_SECONDS)

    threading.Thread(target=loop, daemon=True, name="housekeeping").start()
