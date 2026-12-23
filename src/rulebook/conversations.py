"""Conversations: their messages, per-conversation settings and workspace, stored in app.db.

A conversation belongs to a logged-in user (owner_id) or, without login, to a browser session
(session_id); it may be bound to a project (its dossier is then the context of every answer).

- settings (JSON): model, top_k, max_searches, hybrid, corpora (ids switched on; null = the
  admin's default, an empty list = none). Defaults from app_settings.load(); checked with
  checked_settings() whenever read, so a removed model or corpus never breaks an old conversation.
- workspace (JSON, the Workspace dataclass): what the assistant works with besides the chat:
  the project input (uploaded files as text, notes), the work product (Markdown document), the
  decision diagrams, and every passage found, each with a fixed number ("[3]" means the same
  passage in every answer and in the work product). The page changes only the project input
  and the agent only its own part, each through update_workspace() (read and write in one
  transaction), so neither overwrites the other.
- messages: role, content, steps (what the agent did: the search-steps view), sources (passages
  found for that answer), settings (what it was made with; "stopped": True if cancelled), run_id.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import PurePath

from rulebook import app_settings, costs, db, settings

TITLE_LENGTH = 80
MAX_PROJECT_FILES = 10  # Files in the project input of one conversation.
MAX_NOTES_CHARS = 20_000  # Longest project notes.
MAX_FILE_NAME = 120
_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Citations ---

def citation_numbers(text: str) -> list[int]:
    """The passage numbers cited in `text` ("[1]", "[2, 5]"), each once, in order of appearance."""
    numbers: list[int] = []
    for match in _CITATION.finditer(text or ""):
        for number in map(int, re.findall(r"\d+", match.group(1))):
            if number not in numbers:
                numbers.append(number)
    return numbers


# --- Workspace ---

@dataclass
class Workspace:
    """State of one conversation besides its messages."""

    project_files: dict[str, str] = field(default_factory=dict)  # file name → extracted text
    project_notes: str = ""
    document_title: str = ""
    document: str = ""  # the work product (Markdown); "" until the assistant writes one
    diagrams: list[dict] = field(default_factory=list)  # {"title", "steps"}, oldest first
    sources: dict[str, dict] = field(default_factory=dict)  # passage id (str) → Hit fields + "number"

    @classmethod
    def from_json(cls, raw: str | dict | None) -> Workspace:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    # Project input
    def project_input(self) -> str:
        """Notes and file texts as one text for the model ("" if none), cut at MAX_PROJECT_INPUT_CHARS."""
        parts = []
        if self.project_notes.strip():
            parts.append(f"Notes from the user:\n{self.project_notes.strip()}")
        parts += [f"File: {name}\n{text}" for name, text in self.project_files.items()]
        text = "\n\n---\n\n".join(parts)
        if len(text) > settings.MAX_PROJECT_INPUT_CHARS:
            text = text[: settings.MAX_PROJECT_INPUT_CHARS] + "\n[... the rest of the project input was cut: too long]"
        return text

    def project_input_size(self) -> int:
        """Characters of the project input (notes and files)."""
        return len(self.project_notes) + sum(map(len, self.project_files.values()))

    def project_input_is_cut(self) -> bool:
        return self.project_input_size() > settings.MAX_PROJECT_INPUT_CHARS

    def add_project_file(self, name: str, text: str) -> tuple[str, str | None]:
        """Store an uploaded file's text, within the caps (MAX_PROJECT_FILES files, at most
        MAX_PROJECT_INPUT_CHARS characters of input in all). A file with the name of a stored one
        replaces it. Returns the name used and an i18n key if the file was refused
        ("ask.upload_too_many", "ask.upload_no_room") or cut to the room left ("ask.upload_cut")."""
        name = PurePath(name.replace("\\", "/")).name.strip()[:MAX_FILE_NAME] or "file"
        if name not in self.project_files and len(self.project_files) >= MAX_PROJECT_FILES:
            return name, "ask.upload_too_many"
        room = settings.MAX_PROJECT_INPUT_CHARS - (self.project_input_size() - len(self.project_files.get(name, "")))
        if room <= 0:
            return name, "ask.upload_no_room"
        self.project_files[name] = text[:room]
        return name, "ask.upload_cut" if len(text) > room else None

    # Sources
    def add_source(self, hit: dict) -> dict:
        """Register a passage (Hit fields as a dict) and return it with its number.

        A passage found again keeps its number but takes the ranks of the latest search.
        """
        key = str(hit["passage_id"])
        number = self.sources[key]["number"] if key in self.sources else len(self.sources) + 1
        self.sources[key] = {**hit, "number": number}
        return self.sources[key]

    def sources_by_number(self, numbers: list[int] | None = None) -> list[dict]:
        found = sorted(self.sources.values(), key=lambda s: s["number"])
        return [s for s in found if numbers is None or s["number"] in numbers]

    def passage_ids(self) -> dict[int, int]:
        """Number → passage id (to turn "[3]" into a link to the source)."""
        return {s["number"]: s["passage_id"] for s in self.sources.values()}

    # Work product
    def set_diagram(self, title: str, steps: list[dict], default_title: str = "Diagram") -> None:
        """Add a decision diagram, or replace the one with the same title (it moves to the end).

        default_title: the title of a diagram the model gave none (in the visitor's language)."""
        title = title.strip()[:120] or default_title
        self.diagrams = [d for d in self.diagrams if d["title"] != title]
        self.diagrams.append({"title": title, "steps": steps})

    def cited_in_document(self) -> list[dict]:
        return self.sources_by_number(citation_numbers(self.document))


def reference_line(source: dict, page_word: str = "p.") -> str:
    """'[3] Title, section, p. 12' for exports."""
    parts = [f"[{source['number']}] {source.get('title') or source.get('file_name', '')}"]
    if source.get("section"):
        parts.append(source["section"])
    if source.get("page"):
        parts.append(f"{page_word} {source['page']}")
    return ", ".join(parts)


# --- Project input files ---

class UploadError(ValueError):
    """An upload that cannot be read; the message is an i18n key (ask.upload_*)."""


def read_upload(file_name: str, data: bytes) -> str:
    """The text of an uploaded PDF, TXT or MD file (PyMuPDF for PDFs). Raises UploadError."""
    suffix = PurePath(file_name).suffix.lower()
    if suffix not in settings.ALLOWED_EXTENSIONS:
        raise UploadError("ask.upload_type")
    if len(data) > settings.MAX_UPLOAD_MB * 1024 * 1024:
        raise UploadError("ask.upload_too_large")
    if suffix == ".pdf":
        import pymupdf

        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                text = "\n\n".join(page.get_text().strip() for page in pdf)
        except Exception as error:  # noqa: BLE001 — any parse failure is "unreadable"
            raise UploadError("ask.upload_unreadable") from error
    else:
        text = data.decode("utf-8", errors="replace")
    if not text.strip():
        raise UploadError("ask.upload_empty")
    return text.strip()


# --- Settings ---

def default_settings() -> dict:
    """Settings of a new conversation: the admin's defaults (app_settings).

    corpora: the admin's list, or None if the admin switched all on (app_settings stores
    that as an empty list); in a conversation an empty list means "none switched on".
    """
    saved = app_settings.load()
    out = {key: saved[key] for key in ("model", "top_k", "max_searches", "hybrid")}
    out["corpora"] = list(saved["corpora"]) or None
    return out


def checked_settings(values: dict | None, corpus_ids: list[str] | None = None) -> dict:
    """`values` made valid: unknown model / out-of-range numbers fall back to the defaults.

    corpora: a missing key or None means the admin's default (all corpora if the admin chose
    none); a list is the visitor's choice, and an empty list stays empty (nothing is searched,
    the page warns). corpus_ids: the corpora that exist; ids no longer there are dropped.
    """
    defaults = default_settings()
    values = values or {}
    checked = app_settings.checked({**defaults, **{k: v for k, v in values.items() if k != "corpora"}})
    out = {key: checked[key] for key in ("model", "top_k", "max_searches", "hybrid")}
    chosen = values.get("corpora")
    if chosen is None:
        chosen = defaults["corpora"]
        if chosen is None:  # all of them
            chosen = list(corpus_ids) if corpus_ids is not None else []
    chosen = [c for c in chosen if isinstance(c, str)] if isinstance(chosen, list) else []
    if corpus_ids is not None:
        chosen = [c for c in chosen if c in corpus_ids]
    out["corpora"] = chosen
    return out


# --- Persistence ---

def _row(row) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    out["settings"] = json.loads(out["settings"] or "{}")
    out["workspace"] = Workspace.from_json(out["workspace"])
    return out


def create(owner_id: int | None, session_id: str | None, project_id: int | None = None,
           conversation_settings: dict | None = None) -> int:
    now = _now()
    with db.app() as con:
        cur = con.execute(
            "INSERT INTO conversations (owner_id, session_id, project_id, title, settings, workspace, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (owner_id, None if owner_id is not None else session_id, project_id, "",
             json.dumps(conversation_settings or default_settings()), Workspace().to_json(), now, now),
        )
        return cur.lastrowid


def get(conversation_id: int) -> dict | None:
    """The conversation row with settings (dict) and workspace (Workspace) parsed."""
    with db.app() as con:
        return _row(con.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone())


def list_for(owner_id: int | None, session_id: str | None) -> list[dict]:
    """A visitor's conversations, last changed first, with message count and cost."""
    where, param = ("c.owner_id=?", owner_id) if owner_id is not None else ("c.owner_id IS NULL AND c.session_id=?", session_id)
    with db.app() as con:
        rows = con.execute(
            f"SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS n_messages,"
            f" (SELECT SUM(cost) FROM ledger l WHERE l.conversation_id=c.id) AS cost"
            f" FROM conversations c WHERE {where} ORDER BY c.updated_at DESC",
            (param,),
        ).fetchall()
    return [_row(r) for r in rows]


def messages(conversation_id: int) -> list[dict]:
    with db.app() as con:
        rows = con.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conversation_id,)).fetchall()
    out = []
    for r in rows:
        m = dict(r)
        for key in ("steps", "sources", "settings"):
            m[key] = json.loads(m[key] or ("{}" if key == "settings" else "[]"))
        out.append(m)
    return out


def add_message(conversation_id: int, role: str, content: str, steps: list | None = None,
                sources: list | None = None, used_settings: dict | None = None, run_id: str | None = None) -> int:
    """Store a message; the first user message becomes the title."""
    now = _now()
    with db.app() as con:
        cur = con.execute(
            "INSERT INTO messages (conversation_id, role, content, steps, sources, settings, run_id, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (conversation_id, role, content, json.dumps(steps or [], ensure_ascii=False),
             json.dumps(sources or [], ensure_ascii=False), json.dumps(used_settings or {}), run_id, now),
        )
        con.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id))
        if role == "user":
            con.execute("UPDATE conversations SET title=? WHERE id=? AND title=''",
                        (" ".join(content.split())[:TITLE_LENGTH], conversation_id))
        return cur.lastrowid


def delete_message(message_id: int) -> None:
    with db.app() as con:
        con.execute("DELETE FROM messages WHERE id=?", (message_id,))


def answered(items: list[dict]) -> list[dict]:
    """The messages without questions that got no answer (the server restarted while it was
    being answered): each user message is kept only if an assistant message follows it."""
    return [m for i, m in enumerate(items)
            if m["role"] != "user" or (i + 1 < len(items) and items[i + 1]["role"] == "assistant")]


def save_settings(conversation_id: int, values: dict) -> None:
    with db.app() as con:
        con.execute("UPDATE conversations SET settings=?, updated_at=? WHERE id=?",
                    (json.dumps(values), _now(), conversation_id))


def save_workspace(conversation_id: int, workspace: Workspace) -> None:
    """Replace the whole workspace. Only for a workspace nobody else can be changing; pages and
    the agent use update_workspace()."""
    with db.app() as con:
        con.execute("UPDATE conversations SET workspace=?, updated_at=? WHERE id=?",
                    (workspace.to_json(), _now(), conversation_id))


def update_workspace(conversation_id: int, change: Callable[[Workspace], object]):
    """Read the workspace, apply `change(workspace)` and save it, in one write transaction, so
    a change made meanwhile by someone else (an answer finishing, an upload in another tab) is
    never overwritten. Returns what `change` returned (None if the conversation is gone)."""
    with db.app() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT workspace FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        if row is None:
            return None
        workspace = Workspace.from_json(row["workspace"])
        result = change(workspace)
        con.execute("UPDATE conversations SET workspace=?, updated_at=? WHERE id=?",
                    (workspace.to_json(), _now(), conversation_id))
        return result


def rename(conversation_id: int, title: str) -> None:
    with db.app() as con:
        con.execute("UPDATE conversations SET title=? WHERE id=?", (title.strip()[:TITLE_LENGTH], conversation_id))


def delete(conversation_id: int) -> None:
    """Delete a conversation with its messages (costs stay in the ledger)."""
    with db.app() as con:
        con.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))


def active_run(conversation_id: int) -> str | None:
    """The id of the conversation's unfinished answer run, if any (to re-attach after a reload)."""
    with db.app() as con:
        row = con.execute(
            "SELECT id FROM runs WHERE conversation_id=? AND kind='answer' AND status='running'"
            " ORDER BY created_at DESC LIMIT 1", (conversation_id,)
        ).fetchone()
    return row["id"] if row else None


def usage(conversation_id: int) -> list[dict]:
    """Costs of the conversation per model (costs.by_model)."""
    return costs.by_model("conversation_id=?", (conversation_id,))


def run_costs(conversation_id: int) -> dict[str, float]:
    """Run id → what that answer cost (all its requests), for the cost line under each answer."""
    with db.app() as con:
        rows = con.execute("SELECT run_id, SUM(cost) AS cost FROM ledger WHERE conversation_id=? AND run_id IS NOT NULL"
                           " GROUP BY run_id", (conversation_id,)).fetchall()
    return {r["run_id"]: r["cost"] for r in rows}


def bundle(conversation_id: int) -> dict | None:
    """Everything of one conversation, for export: id, title, project_id, settings, workspace
    (as dict), messages, usage, created_at, updated_at."""
    row = get(conversation_id)
    if row is None:
        return None
    return {
        "id": row["id"], "title": row["title"], "project_id": row["project_id"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "settings": row["settings"], "workspace": asdict(row["workspace"]),
        "messages": messages(conversation_id), "usage": usage(conversation_id),
    }
