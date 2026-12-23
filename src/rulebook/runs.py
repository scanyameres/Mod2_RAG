"""Runs: every long action (an answer, a project analysis, adding a document) runs on the
server, in a worker thread, and writes what happens as numbered events to app.db.

The browser never holds the state: it follows a run's events over Server-Sent Events
(web/app.py, /runs/<id>/events) and can reconnect at any time from the last event it saw, so
a reload, a second tab or a slow network never loses an answer, and nothing in the page has to
be locked while a run works.

    run_id = runs.start("answer", work, owner_id=..., conversation_id=...)

`work(run)` is called in a worker thread; it reports with `run.emit(type, **payload)`. When it
returns, the run is "done" (a final "done" event carries its return value if that is a dict);
when it raises, "failed" with a "failed" event (named so, not "error", because browsers fire
their own "error" event on an EventSource whenever the connection drops). Text deltas are coalesced (`run.delta(text)`)
so a streamed answer writes a few events per second, not one per token.

Event types used by the app (payload in brackets):
- status [text]           a step started ("Searching …"); shown in the status line
- stage [stage]           flow-diagram stage (flow.STAGES): you | guard | model | search | tools | answer
- tool_call [tool, text]  / tool_result [tool, text, sources]
- delta [text]            more answer text
- usage [model, input_tokens, output_tokens, cost]
- progress [done, total, text]
- decision [document_id, title, verdict]   the triage decided one document
- blocked [text]          the guard refused the question
- failed [code, text]      code: no_key | timeout | rate_limit | provider | restarted | failed;
                          the page shows the translated text of the code (detail only in the log)
- done [...]

At most one answer runs per conversation, one analysis and one check per project, and one
library job (parse or embed) at a time (unique indexes in db.py): `start` raises `Busy`
otherwise, atomically.
"""

import json
import sqlite3
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from rulebook import db

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="run")
_cancel: set[str] = set()
DELTA_INTERVAL = 0.12  # Seconds between two written text deltas.


class Busy(Exception):
    """Another run of this kind is still working on the same conversation or project."""


def failure_code(exc: BaseException) -> str:
    """A short code for the page (translated there); the details stay in the server log."""
    name = type(exc).__name__
    if isinstance(exc, KeyError) and "OPENROUTER_API_KEY" in str(exc):
        return "no_key"
    if name in ("APITimeoutError", "TimeoutException", "ReadTimeout"):
        return "timeout"
    if name == "RateLimitError":
        return "rate_limit"
    if name in ("APIConnectionError", "APIStatusError", "InternalServerError", "ConnectError"):
        return "provider"
    return "failed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Run:
    """Handle passed to the work function."""

    def __init__(self, run_id: str, owner_id: int | None, session_id: str | None,
                 project_id: int | None, conversation_id: int | None) -> None:
        self.id = run_id
        self.owner_id = owner_id
        self.session_id = session_id
        self.project_id = project_id
        self.conversation_id = conversation_id
        self._seq = 0
        self._lock = threading.Lock()
        self._pending: list[str] = []
        self._last_delta = 0.0

    def emit(self, type_: str, **payload) -> None:
        """Write one event (flushes pending text first, so order is kept)."""
        with self._lock:
            self._flush_locked()
            self._write(type_, payload)

    def delta(self, text: str) -> None:
        """Add answer text; written at most every DELTA_INTERVAL seconds."""
        with self._lock:
            self._pending.append(text)
            if time.monotonic() - self._last_delta >= DELTA_INTERVAL:
                self._flush_locked()

    def flush(self) -> None:
        with self._lock:
            self._flush_locked()

    @property
    def cancelled(self) -> bool:
        return self.id in _cancel

    def _flush_locked(self) -> None:
        if self._pending:
            self._write("delta", {"text": "".join(self._pending)})
            self._pending.clear()
            self._last_delta = time.monotonic()

    def _write(self, type_: str, payload: dict) -> None:
        self._seq += 1
        with db.app() as con:
            con.execute(
                "INSERT INTO run_events (run_id, seq, type, payload) VALUES (?,?,?,?)",
                (self.id, self._seq, type_, json.dumps(payload, ensure_ascii=False, default=str)),
            )


def start(
    kind: str,
    work: Callable[[Run], dict | None],
    *,
    owner_id: int | None = None,
    session_id: str | None = None,
    project_id: int | None = None,
    conversation_id: int | None = None,
    wait: bool = False,
) -> str:
    """Create a run and execute `work` in a worker thread. Returns the run id.

    wait=True runs it in the calling thread (tests, command-line tools).
    """
    run_id = uuid.uuid4().hex
    try:
        with db.app() as con:
            con.execute(
                "INSERT INTO runs (id, kind, owner_id, session_id, project_id, conversation_id, status, created_at)"
                " VALUES (?,?,?,?,?,?,'running',?)",
                (run_id, kind, owner_id, session_id, project_id, conversation_id, _now()),
            )
    except sqlite3.IntegrityError as exc:  # the unique indexes: one at a time
        raise Busy(kind) from exc
    run = Run(run_id, owner_id, session_id, project_id, conversation_id)

    def execute() -> None:
        status, error = "done", ""
        try:
            result = work(run)
            run.flush()
            run.emit("done", **(result or {}))
            if run.cancelled:
                status = "cancelled"
        except Exception as exc:  # noqa: BLE001 — reported to the user as an event
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
            run.flush()
            run.emit("failed", code=failure_code(exc), text=error)
        finally:
            _cancel.discard(run_id)
            with db.app() as con:
                con.execute("UPDATE runs SET status=?, error=?, finished_at=? WHERE id=?", (status, error, _now(), run_id))

    if wait:
        execute()
    else:
        _pool.submit(execute)
    return run_id


def cancel(run_id: str) -> None:
    """Ask a run to stop; work functions check `run.cancelled` between steps."""
    if not is_finished(run_id):  # unknown or finished ids are not kept
        _cancel.add(run_id)


def get(run_id: str) -> dict | None:
    with db.app() as con:
        row = con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def events(run_id: str, after: int = 0) -> list[dict]:
    """Events with seq > after, oldest first: {seq, type, payload (dict)}."""
    with db.app() as con:
        rows = con.execute(
            "SELECT seq, type, payload FROM run_events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, after)
        ).fetchall()
    return [{"seq": r["seq"], "type": r["type"], "payload": json.loads(r["payload"])} for r in rows]


def is_finished(run_id: str) -> bool:
    run = get(run_id)
    return run is None or run["status"] != "running"


def mark_interrupted() -> None:
    """At start-up: runs left 'running' by a stopped server are marked failed."""
    with db.app() as con:
        ids = [r[0] for r in con.execute("SELECT id FROM runs WHERE status='running'")]
        for run_id in ids:  # pages following them learn why they stopped
            seq = con.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id=?", (run_id,)).fetchone()[0]
            con.execute("INSERT INTO run_events (run_id, seq, type, payload) VALUES (?,?,?,?)",
                        (run_id, seq, "failed", json.dumps({"code": "restarted", "text": "server restarted"})))
        con.execute("UPDATE runs SET status='failed', error='server restarted', finished_at=? WHERE status='running'", (_now(),))
