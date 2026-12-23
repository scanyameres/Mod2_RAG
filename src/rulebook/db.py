"""The two SQLite databases, and the only module that opens them.

- library.db: derived from the documents in library/ (rebuildable at any time, committed so a
  fresh deploy answers at once). Corpora, documents, their trees (nodes), passages with
  keyword index (FTS5) and optional embeddings.
- app.db: what people create (users, projects, facts, decisions, conversations, runs, costs,
  app settings). Never rebuilt; backed up (backup.py).

Usage: `with db.app() as con: con.execute(...)` commits on success and rolls back on error.
Every call opens its own connection (SQLite connections are cheap, and the worker threads of
runs.py must not share one). Rows are sqlite3.Row (access by column name).

Tests call configure() with temporary paths before anything else.
"""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from rulebook import settings

_paths = {"library": settings.LIBRARY_DB, "app": settings.APP_DB}
_initialised: set[str] = set()
_lock = threading.Lock()
# Called after a commit that changed app.db (set by backup.start_watcher; None = no backup).
after_app_change = None

LIBRARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS corpora (
    id TEXT PRIMARY KEY,            -- folder name under library/, e.g. "cte"
    name TEXT NOT NULL,             -- English name
    names TEXT NOT NULL DEFAULT '{}',        -- JSON {lang: name}
    description TEXT NOT NULL DEFAULT '',
    descriptions TEXT NOT NULL DEFAULT '{}', -- JSON {lang: description}
    jurisdiction TEXT NOT NULL DEFAULT '',   -- path, e.g. "es", "es/ct", "es/ct/terrassa"
    domain TEXT NOT NULL DEFAULT 'building',
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,            -- "<corpus id>/<file name>"
    corpus_id TEXT NOT NULL REFERENCES corpora(id),
    file_name TEXT NOT NULL,
    title TEXT NOT NULL,
    pages INTEGER NOT NULL DEFAULT 0,
    words INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL,
    structure TEXT NOT NULL DEFAULT 'none',  -- bookmarks | headings | none
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (           -- the document's tree: parts, sections, articles
    id INTEGER PRIMARY KEY AUTOINCREMENT,      -- never reused: an old id never points at other text
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,      -- order within the document (pre-order)
    depth INTEGER NOT NULL,         -- 1 = top level
    title TEXT NOT NULL,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS nodes_doc ON nodes(document_id, position);
CREATE TABLE IF NOT EXISTS passages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,      -- cited by answers: never reused (see nodes)
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    node_id INTEGER REFERENCES nodes(id) ON DELETE CASCADE,  -- deepest node containing it
    page INTEGER NOT NULL,          -- 1-based
    kind TEXT NOT NULL DEFAULT 'binding',  -- binding | commentary (by font size, see ingest.py)
    text TEXT NOT NULL,
    section TEXT NOT NULL DEFAULT '',        -- titles of the nodes above, joined with " › "
    embedding BLOB                  -- float16 vector, or NULL
);
CREATE INDEX IF NOT EXISTS passages_doc ON passages(document_id, page);
CREATE INDEX IF NOT EXISTS passages_node ON passages(node_id);
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
    search_text, content='', contentless_delete=1, tokenize='unicode61 remove_diacritics 2'
);                                  -- rowid = passages.id; file + section + text
"""

APP_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',       -- user | admin
    created_at TEXT NOT NULL,
    session_version INTEGER NOT NULL DEFAULT 0  -- raised on logout / new password: older cookies stop working
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER REFERENCES users(id),   -- NULL: made without login (session_id set)
    session_id TEXT,
    name TEXT NOT NULL,
    brief TEXT NOT NULL DEFAULT '',          -- what the user wrote about the project
    jurisdiction TEXT NOT NULL DEFAULT '',   -- e.g. "es/ct/terrassa"; decides the corpora in scope
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_files (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    text TEXT NOT NULL,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    key TEXT NOT NULL,              -- e.g. "use", "built_area_m2" (dossier.FACT_KEYS)
    value TEXT NOT NULL DEFAULT '', -- '' = missing
    source TEXT NOT NULL DEFAULT 'user',     -- user | brief | derived
    quote TEXT NOT NULL DEFAULT '', -- words of the brief it was taken from
    confirmed INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, key)
);
CREATE TABLE IF NOT EXISTS decisions (        -- one per document and per node in scope
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    node_id INTEGER NOT NULL DEFAULT 0,      -- 0 = the document as a whole
    verdict TEXT NOT NULL,          -- applies | check | not_applicable
    reason TEXT NOT NULL DEFAULT '',
    quote TEXT NOT NULL DEFAULT '', -- exclusion quote (required for not_applicable)
    facts_used TEXT NOT NULL DEFAULT '[]',   -- JSON list of fact keys
    run_id TEXT,
    decided_at TEXT NOT NULL,
    PRIMARY KEY (project_id, document_id, node_id)
);
CREATE TABLE IF NOT EXISTS reviews (          -- the user's own review of the dossier
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    node_id INTEGER NOT NULL DEFAULT 0,      -- 0 = the document: the user's call on a "to check" document
    status TEXT NOT NULL DEFAULT '',         -- section: '' (to review) | complies | action | not_relevant;
                                             -- document: '' | applies | not_relevant
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, document_id, node_id)
);
CREATE TABLE IF NOT EXISTS checks (           -- automatic check of a section against the project's documents
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    node_id INTEGER NOT NULL,
    suggestion TEXT NOT NULL,       -- complies | action | missing_data | not_relevant
    requirements TEXT NOT NULL DEFAULT '[]', -- JSON list: requirement, status, quotes, explanation
    source_hash TEXT NOT NULL,      -- of the project's text it was checked against
    run_id TEXT,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (project_id, document_id, node_id)
);
CREATE TABLE IF NOT EXISTS gaps (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    regulation TEXT NOT NULL DEFAULT '',
    run_id TEXT
);
CREATE TABLE IF NOT EXISTS changes (          -- history of fact changes and what they changed
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    fact_key TEXT NOT NULL,
    old_value TEXT NOT NULL,
    new_value TEXT NOT NULL,
    diff TEXT NOT NULL DEFAULT '[]',         -- JSON list of {document_id, node_id, title, before, after, reason}
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER REFERENCES users(id),
    session_id TEXT,                -- set when made without login
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    settings TEXT NOT NULL DEFAULT '{}',     -- JSON: model, top_k, max_searches, hybrid, corpora
    workspace TEXT NOT NULL DEFAULT '{}',    -- JSON: notes, files, work product, diagrams, sources
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,             -- user | assistant
    content TEXT NOT NULL,
    steps TEXT NOT NULL DEFAULT '[]',        -- JSON: the agent's steps (search steps view)
    sources TEXT NOT NULL DEFAULT '[]',      -- JSON: numbered passages cited
    settings TEXT NOT NULL DEFAULT '{}',     -- JSON: settings the answer was made with
    run_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,             -- answer | analyse | ingest | ...
    owner_id INTEGER,
    session_id TEXT,
    project_id INTEGER,
    conversation_id INTEGER,
    status TEXT NOT NULL,           -- running | done | failed | cancelled
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS ledger (           -- every paid model or embedding request
    id INTEGER PRIMARY KEY,
    owner_id INTEGER,
    session_id TEXT,
    account TEXT NOT NULL DEFAULT 'user',    -- user | library (paid by the admin)
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL,                      -- NULL = no price known
    run_id TEXT,
    conversation_id INTEGER,
    project_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ledger_owner ON ledger(owner_id);
CREATE INDEX IF NOT EXISTS ledger_session ON ledger(session_id);         -- anonymous visitors' spending
CREATE INDEX IF NOT EXISTS ledger_conversation ON ledger(conversation_id);  -- costs per conversation
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL             -- JSON
);
-- At most one running answer per conversation, one analysis and one check per project, and one
-- library job (parse or embed) at all (runs.start raises runs.Busy): two at once would overwrite
-- each other's results.
-- Ids of deleted projects and conversations may be given again (SQLite reuses the highest id):
-- unlink their runs and ledger rows, so a new project never shows an old one's analysis.
CREATE TRIGGER IF NOT EXISTS project_deleted AFTER DELETE ON projects BEGIN
    UPDATE runs SET project_id = NULL WHERE project_id = OLD.id;
    UPDATE ledger SET project_id = NULL WHERE project_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS conversation_deleted AFTER DELETE ON conversations BEGIN
    UPDATE runs SET conversation_id = NULL WHERE conversation_id = OLD.id;
    UPDATE ledger SET conversation_id = NULL WHERE conversation_id = OLD.id;
END;
CREATE UNIQUE INDEX IF NOT EXISTS one_running_answer ON runs(conversation_id)
    WHERE status = 'running' AND kind = 'answer' AND conversation_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_running_analysis ON runs(project_id)
    WHERE status = 'running' AND kind = 'analyse' AND project_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_running_check ON runs(project_id)
    WHERE status = 'running' AND kind = 'check' AND project_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_running_library_job ON runs(status)
    WHERE status = 'running' AND kind IN ('ingest', 'embed');
CREATE TABLE IF NOT EXISTS secrets (          -- made by the app itself (e.g. the cookie key)
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def configure(library_path: Path | None = None, app_path: Path | None = None) -> None:
    """Point the module at other database files (tests, tools)."""
    with _lock:
        if library_path is not None:
            _paths["library"] = Path(library_path)
            _initialised.discard("library")
        if app_path is not None:
            _paths["app"] = Path(app_path)
            _initialised.discard("app")


def path(name: str) -> Path:
    """File of database `name` ("library" or "app")."""
    return _paths[name]


def _open(name: str) -> sqlite3.Connection:
    file = _paths[name]
    file.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(file, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 30000")
    if name not in _initialised:
        with _lock:
            if name not in _initialised:
                con.execute("PRAGMA journal_mode = WAL")
                con.executescript(LIBRARY_SCHEMA if name == "library" else APP_SCHEMA)
                if name == "app":
                    _upgrade_app(con)
                con.commit()
                _initialised.add(name)
    return con


def _upgrade_app(con: sqlite3.Connection) -> None:
    """Add columns that an app.db made by an older version (or restored from an older backup) lacks."""
    columns = {row["name"] for row in con.execute("PRAGMA table_info(users)")}
    if "session_version" not in columns:
        con.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")


@contextmanager
def _connection(name: str) -> Iterator[sqlite3.Connection]:
    con = _open(name)
    try:
        yield con
        changed = con.total_changes > 0
        con.commit()
        if changed and name == "app" and after_app_change:
            after_app_change()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def library() -> AbstractContextManager[sqlite3.Connection]:
    """Connection to library.db (commits on success)."""
    return _connection("library")


def app() -> AbstractContextManager[sqlite3.Connection]:
    """Connection to app.db (commits on success)."""
    return _connection("app")
