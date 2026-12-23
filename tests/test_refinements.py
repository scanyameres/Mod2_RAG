"""Refinements: safe Markdown, project editing, free library search, accounts, housekeeping,
the cookie key, price estimates."""

import threading
from datetime import datetime, timedelta, timezone

import pymupdf
import pytest
from fastapi.testclient import TestClient

from rulebook import config, costs, db, dossier, housekeeping, library, runs, users
from rulebook.web import routes_ask
from rulebook.web.app import app
from rulebook.web.common import attachment


def _pdf(text: str = "") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    return doc.tobytes()


# --- Markdown from the model never becomes active HTML ---

def test_markdown_links_and_images_are_neutralised():
    html = str(routes_ask.render_markdown(
        "[click](javascript:alert(1)) [data](data:text/html,x) ![x](https://evil.example/p.png) "
        "[ok](https://www.boe.es) [inside](/library) <script>alert(2)</script>"))
    assert "javascript:" not in html and "data:text" not in html and "<img" not in html
    assert "<script>" not in html
    assert 'href="https://www.boe.es" target="_blank" rel="noopener noreferrer"' in html
    assert 'href="/library"' in html


# --- Projects: edit, files without text, delete ---

def _client_with_project():
    client = TestClient(app)
    client.get("/projects")  # gets the visitor cookie
    sid = client.cookies.get("rb")
    from rulebook.web.common import _serializer

    session_id = _serializer().loads(sid)["sid"]
    project_id = dossier.create_project(None, session_id, "Café", "A café in Terrassa", "es/ct/terrassa")
    return client, project_id


def test_edit_project_and_files(monkeypatch):
    client, project_id = _client_with_project()
    assert client.get(f"/p/{project_id}/edit").status_code == 200
    response = client.post(f"/p/{project_id}/edit", data={"name": "Café Raval", "brief": "New brief"},
                           files=[("files", ("scan.pdf", _pdf(), "application/pdf"))], follow_redirects=False)
    assert "error=empty_files" in response.headers["location"]  # a PDF without text is reported
    assert dossier.project(project_id)["name"] == "Café Raval"
    files = dossier.project_files(project_id)
    assert files[0]["text"] == ""
    client.post(f"/p/{project_id}/files/{files[0]['id']}/remove")
    assert dossier.project_files(project_id) == []
    # A damaged PDF does not break anything either.
    assert dossier.file_text("broken.pdf", b"%PDF-1.7 nonsense") == ""


def test_new_project_with_only_a_scan_is_refused(monkeypatch):
    monkeypatch.setattr(dossier, "jurisdictions", lambda lang: [("es/ct/terrassa", "Terrassa")])
    client = TestClient(app)
    response = client.post("/projects", data={"name": "X", "brief": "", "jurisdiction": "es/ct/terrassa"},
                           files=[("files", ("scan.pdf", _pdf(), "application/pdf"))], follow_redirects=False)
    assert "error=no_text" in response.headers["location"]
    assert not dossier.projects_for(None, "anything")


def test_delete_project_keeps_its_conversations():
    client, project_id = _client_with_project()
    project = dossier.project(project_id)
    with db.app() as con:
        conversation_id = con.execute(
            "INSERT INTO conversations (session_id, project_id, created_at, updated_at) VALUES (?,?,?,?)",
            (project["session_id"], project_id, "2026-01-01", "2026-01-01")).lastrowid
    other = TestClient(app)
    assert other.post(f"/p/{project_id}/delete").status_code == 403  # not theirs
    client.post(f"/p/{project_id}/delete")
    assert dossier.project(project_id) is None
    with db.app() as con:
        assert con.execute("SELECT project_id FROM conversations WHERE id=?", (conversation_id,)).fetchone()[0] is None


# --- Free keyword search on the library page ---

def test_library_search_fragment(monkeypatch):
    calls = []
    monkeypatch.setattr(library, "corpora", lambda: [library.Corpus(id="cte", name="CTE")])

    def search(query, corpus_ids, hybrid=True, k=6, document_ids=None):
        calls.append((query, corpus_ids, hybrid))
        return [library.Hit(1, "cte/a.pdf", "cte", "a.pdf", "DB SUA", "4.3 Rampas", 27, "binding", "Pendiente 12%", 1.0)], []

    monkeypatch.setattr(library, "search", search)
    client = TestClient(app)
    page = client.get("/library/search", params={"q": "rampa pendiente"}, headers={"HX-Request": "true"}).text
    assert "DB SUA" in page and 'hx-get="/source/1"' in page
    assert calls == [("rampa pendiente", ["cte"], False)]  # keyword-only: free
    assert client.get("/library/search", params={"q": "de la"}, headers={"HX-Request": "true"}).status_code == 200
    assert len(calls) == 1  # only stopwords: no search at all


# --- Account: own password ---

def test_change_own_password():
    users.create("ana", "secret1")
    client = TestClient(app)
    assert client.get("/account", follow_redirects=False).status_code == 303  # not logged in
    client.post("/login", data={"username": "ana", "password": "secret1"})
    assert client.post("/account/password", data={"current": "wrong!", "password": "newpass"}).status_code == 400
    client.post("/account/password", data={"current": "secret1", "password": "newpass"})
    assert users.authenticate("ana", "newpass")
    assert client.get("/account", follow_redirects=False).status_code == 200  # this browser stays in


def test_logout_and_new_password_end_copied_cookies():
    users.create("ana", "secret1")
    client = TestClient(app)
    client.post("/login", data={"username": "ana", "password": "secret1"})
    copied = client.cookies.get("rb")
    other = TestClient(app, cookies={"rb": copied})
    assert other.get("/account", follow_redirects=False).status_code == 200
    client.post("/logout")
    assert other.get("/account", follow_redirects=False).status_code == 303  # the copy is logged out too

    client.post("/login", data={"username": "ana", "password": "secret1"})
    other = TestClient(app, cookies={"rb": client.cookies.get("rb")})
    users.set_password("ana", "newpass")  # e.g. the admin resets it
    assert other.get("/account", follow_redirects=False).status_code == 303


def test_old_app_database_gets_the_new_column(tmp_path):
    import sqlite3
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '',"
                " password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user', created_at TEXT NOT NULL)")
    con.commit()
    con.close()
    db.configure(app_path=old)
    users.create("ana", "secret1")
    assert users.get(1)["session_version"] == 0


# --- Cookie key and damaged cookies ---

def test_cookie_key_is_kept_in_the_database(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    config.session_secret.cache_clear()
    try:
        first = config.session_secret()
        config.session_secret.cache_clear()
        assert config.session_secret() == first  # same after a "restart"
    finally:
        config.session_secret.cache_clear()


def test_damaged_cookie_gives_a_fresh_visitor():
    client = TestClient(app)
    client.cookies.set("rb", "not-a-valid-cookie")
    assert client.get("/projects").status_code == 200


# --- Housekeeping ---

def test_housekeeping_removes_only_unreachable_work():
    old = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    new = datetime.now(timezone.utc).isoformat()
    users.create("ana", "secret1")
    with db.app() as con:
        con.execute("INSERT INTO projects (session_id, name, brief, jurisdiction, created_at, updated_at)"
                    " VALUES ('stale','a','','es',?,?)", (old, old))
        con.execute("INSERT INTO projects (session_id, name, brief, jurisdiction, created_at, updated_at)"
                    " VALUES ('fresh','b','','es',?,?)", (old, old))
        con.execute("INSERT INTO conversations (session_id, created_at, updated_at) VALUES ('fresh',?,?)", (new, new))
        con.execute("INSERT INTO projects (owner_id, name, brief, jurisdiction, created_at, updated_at)"
                    " VALUES (1,'c','','es',?,?)", (old, old))
        con.execute("INSERT INTO runs (id, kind, status, created_at, finished_at) VALUES ('r1','answer','done',?,?)", (old, old))
        con.execute("INSERT INTO run_events (run_id, seq, type) VALUES ('r1', 1, 'done')")
    assert housekeeping.clean() == {"run_events": 1, "conversations": 0, "projects": 1}
    with db.app() as con:
        assert sorted(r[0] for r in con.execute("SELECT name FROM projects")) == ["b", "c"]


# --- Price estimate next to each model (never waits for the network) ---

def test_answer_estimate_uses_known_prices_only(monkeypatch):
    monkeypatch.setitem(costs._cache, "prices", {"m/x": (1e-6, 5e-6)})
    assert abs(costs.answer_estimate("m/x") - (60_000 * 1e-6 + 2_000 * 5e-6)) < 1e-12
    assert costs.answer_estimate("m/unknown") is None


def test_prefilled_question(monkeypatch):
    monkeypatch.setattr(library, "corpora", lambda: [])
    page = TestClient(app).get("/ask", params={"q": "What about <stairs>?"}).text
    assert "What about &lt;stairs&gt;?</textarea>" in page


# --- Review fixes ---

def test_no_open_redirect():
    client = TestClient(app)
    for back in ("//evil.example/x", "/\\evil.example", "https://evil.example"):
        response = client.get("/lang/ca", params={"back": back}, follow_redirects=False)
        assert response.headers["location"] == "/"
    assert client.get("/lang/ca", params={"back": "/ask?project=3"}, follow_redirects=False).headers["location"] == "/ask?project=3"


def test_runs_belong_to_their_visitor():
    from rulebook import runs

    owner = TestClient(app)
    owner.get("/projects")
    from rulebook.web.common import _serializer

    sid = _serializer().loads(owner.cookies.get("rb"))["sid"]
    run_id = runs.start("answer", lambda run: None, session_id=sid, wait=True)
    stranger = TestClient(app)
    assert stranger.get(f"/runs/{run_id}/events").status_code == 404
    assert stranger.post(f"/runs/{run_id}/cancel").status_code == 404
    response = owner.get(f"/runs/{run_id}/events", headers={"Last-Event-ID": "not-a-number"})
    assert response.status_code == 200 and "event: done" in response.text


def test_passwords_beyond_bcrypt_limit_are_refused():
    import pytest

    with pytest.raises(users.AccountError):
        users.create("ana", "é" * 40)  # 80 bytes
    response = TestClient(app).post("/register", data={"username": "ana", "password": "x" * 100})
    assert response.status_code == 400
    assert users.authenticate("ana", "x" * 100) is None


def test_report_download_with_any_project_name(monkeypatch):
    client, project_id = _client_with_project()
    with db.app() as con:
        con.execute("UPDATE projects SET name='Col·legi 学校' WHERE id=?", (project_id,))
    response = client.get(f"/p/{project_id}/report.md")
    assert response.status_code == 200
    assert "filename*=UTF-8''Col%C2%B7legi" in response.headers["content-disposition"]


def test_changes_to_app_db_mark_the_backup(monkeypatch):
    marked = []
    monkeypatch.setattr(db, "after_app_change", lambda: marked.append(1))
    with db.app() as con:
        con.execute("SELECT 1").fetchone()
    assert not marked  # reading changes nothing
    users.create("ana", "secret1")
    assert marked


def test_a_new_project_never_inherits_a_deleted_ones_runs():
    first = dossier.create_project(None, "s1", "Old", "brief", "es/ct/terrassa")
    with db.app() as con:
        con.execute("INSERT INTO runs (id, kind, project_id, status, created_at) VALUES ('r1','analyse',?, 'done', 'x')",
                    (first,))
    dossier.delete_project(first)
    second = dossier.create_project(None, "s1", "New", "brief", "es/ct/terrassa")
    assert second == first  # SQLite gave the id again…
    assert dossier.last_run(second) is None  # …but not the old analysis


def test_download_names_keep_utf8_and_an_ascii_fallback():
    header = attachment("Edifici d'oficines, Terrassa.pdf")["Content-Disposition"]
    assert 'filename="Edifici_d_oficines__Terrassa.pdf"' in header
    assert "filename*=UTF-8''Edifici%20d%27oficines%2C%20Terrassa.pdf" in header


def test_one_library_job_at_a_time():
    release = threading.Event()
    first = runs.start("ingest", lambda run: release.wait(5))
    try:
        with pytest.raises(runs.Busy):
            runs.start("embed", lambda run: None)
    finally:
        release.set()
    for _ in range(100):
        if runs.is_finished(first):
            break
        threading.Event().wait(0.05)
