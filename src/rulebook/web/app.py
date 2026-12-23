"""The web app: FastAPI, server-rendered pages (Jinja2 + htmx), Server-Sent Events for runs.

Run it with `uv run rulebook` (or start_app.bat). Pages only draw; logic lives in the other
modules of the package. Each area of the app has its own router module:

- routes_ask.py      the chat (main screen), conversations, history, export
- routes_dossier.py  projects, the dossier, fact changes, the report
- routes_library.py  the library, documents, the source viewer (page with highlight), ingest
- routes_admin.py    app settings, accounts (admin)

This module holds what they share: the visitor cookie, login / logout / registration, the
language switch, and the event stream of runs.
"""

import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from rulebook import backup, costs, housekeeping, runs, settings, users
from rulebook.web import routes_admin, routes_ask, routes_dossier, routes_library
from rulebook.web.common import COOKIE, cookie_value, read_visitor, render



@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """At start: restore app.db from the backup if missing, close runs a restart interrupted,
    start the backup watcher, fetch model prices, start the daily housekeeping."""
    backup.restore_if_missing()
    runs.mark_interrupted()
    backup.start_watcher()
    costs.load_prices_in_background()
    housekeeping.start()
    yield
    backup.flush()  # hosts stop the app on deploys and when it sleeps: keep the last changes


app = FastAPI(title="Rulebook", docs_url=None, redoc_url=None, lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=str(settings.PROJECT_ROOT / "src" / "rulebook" / "web" / "static")), name="static")
for module in (routes_ask, routes_dossier, routes_library, routes_admin):
    app.include_router(module.router)


@app.middleware("http")
async def visitor_cookie(request: Request, call_next):
    """Give every visitor a signed cookie; write it again whenever it changed."""
    visitor = read_visitor(request)
    response = await call_next(request)
    if visitor.changed:
        response.set_cookie(COOKIE, cookie_value(visitor), max_age=settings.SESSION_DAYS * 86400,
                            httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return response


def _local(url: str) -> str:
    """`url` if it is a path of this site, else "/" ("//host" and "/\\host" lead elsewhere)."""
    return url if url.startswith("/") and not url.startswith(("//", "/\\")) else "/"


# --- Language ---

@app.get("/lang/{code}")
def set_language(code: str, request: Request, back: str = "/"):
    visitor = read_visitor(request)
    if code in settings.LANGUAGES:
        visitor.lang, visitor.changed = code, True
    return RedirectResponse(_local(back), status_code=303)


# --- Login, registration, logout ---

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, back: str = "/"):
    return render(request, "login.html", back=back, error=None, tab="login")


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), back: str = Form("/")):
    visitor = read_visitor(request)
    user = users.authenticate(username, password)
    if not user:
        return render(request, "login.html", back=back, error="auth.wrong", tab="login", status_code=401)
    _adopt_session_work(visitor.session_id, user["id"])
    visitor.user, visitor.changed = users.get(user["id"]), True
    return RedirectResponse(_local(back), status_code=303)


@app.post("/register")
def register(request: Request, username: str = Form(...), password: str = Form(...), name: str = Form(""),
             back: str = Form("/")):
    visitor = read_visitor(request)
    try:
        user_id = users.create(username, password, name)
    except users.AccountError as error:
        return render(request, "login.html", back=back, error=str(error), tab="register", status_code=400)
    _adopt_session_work(visitor.session_id, user_id)
    visitor.user, visitor.changed = users.get(user_id), True
    backup.changed()
    return RedirectResponse(_local(back), status_code=303)


@app.post("/logout")
def logout(request: Request):
    visitor = read_visitor(request)
    if visitor.user:
        users.end_sessions(visitor.user["id"])  # a copied cookie stops working too
    visitor.user, visitor.changed = None, True
    visitor.session_id = secrets.token_hex(16)  # a fresh anonymous session: nothing of the user stays visible
    return RedirectResponse("/", status_code=303)


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request, saved: str = ""):
    """The visitor's own account: what they spent, and a new password."""
    visitor = read_visitor(request)
    if not visitor.user:
        return RedirectResponse("/login?back=/account", status_code=303)
    return render(request, "account.html", error=None, saved=saved == "1")


@app.post("/account/password")
def change_password(request: Request, current: str = Form(...), password: str = Form(...)):
    visitor = read_visitor(request)
    if not visitor.user:
        return RedirectResponse("/login?back=/account", status_code=303)
    if not users.authenticate(visitor.user["username"], current):
        return render(request, "account.html", error="auth.wrong_current", saved=False, status_code=400)
    try:
        users.set_password(visitor.user["username"], password)  # logs out every other browser
    except users.AccountError as error:
        return render(request, "account.html", error=str(error), saved=False, status_code=400)
    visitor.user, visitor.changed = users.get(visitor.user_id), True  # this browser stays logged in
    backup.changed()
    return RedirectResponse("/account?saved=1", status_code=303)


def _adopt_session_work(session_id: str, user_id: int) -> None:
    """Work done before logging in (projects, conversations, costs) moves to the account."""
    from rulebook import db

    with db.app() as con:
        for table in ("projects", "conversations", "ledger", "runs"):
            con.execute(f"UPDATE {table} SET owner_id=?, session_id=NULL WHERE session_id=? AND owner_id IS NULL",
                        (user_id, session_id))


# --- Runs: follow a run's events (Server-Sent Events, resumable) ---

@app.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request, after: int = 0):
    """Stream the events of a run from `after` (or the Last-Event-ID header) until it ends."""
    visitor = read_visitor(request)
    run = runs.get(run_id)
    if run is None or not visitor.owns(run):  # someone else's run: as if it did not exist
        return Response(status_code=404)
    try:
        last = int(request.headers.get("last-event-id") or after or 0)
    except ValueError:
        last = 0

    async def stream():
        nonlocal last
        idle = 0.0
        while True:
            batch = runs.events(run_id, last)
            for event in batch:
                last = event["seq"]
                yield f"id: {last}\nevent: {event['type']}\ndata: {json.dumps(event['payload'], ensure_ascii=False)}\n\n"
                if event["type"] in ("done", "failed"):
                    return
            if not batch:
                if runs.is_finished(run_id) and not runs.events(run_id, last):
                    yield "event: end\ndata: {}\n\n"
                    return
                idle += 0.15
                if idle >= 15:
                    idle = 0.0
                    yield ": keep-alive\n\n"
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.15)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request):
    run = runs.get(run_id)
    if run is None or not read_visitor(request).owns(run):
        return Response(status_code=404)
    runs.cancel(run_id)
    return {"ok": True}


@app.get("/health")
def health():
    return {"ok": True}


def main() -> None:
    """Entry point of `uv run rulebook`."""
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(prog="rulebook")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))  # hosts set PORT
    args = parser.parse_args()
    # One process: runs live in its threads (a second worker could not cancel or follow them).
    uvicorn.run("rulebook.web.app:app", host=args.host, port=args.port, workers=1)
