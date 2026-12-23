"""A project's dossier: facts, what applies and why, gaps, and what changed.

The dossier is the persistent object a project is built around (docs/rethink/03_design.md):

1. **Facts** (`extract_facts`): one model call takes the decisive facts (FACT_KEYS) from the
   brief and the project's files. A fact whose quote is found word for word in the source is
   taken as stated by the user (confirmed); anything else is "inferred" and stays unconfirmed
   until the user confirms it. Missing facts are shown as questions.
2. **Scope** (no model): the project's jurisdiction selects the corpora (`library.corpora_for`).
3. **Triage** (`triage`): one call per document, in parallel, over the document's outline (depth
   settings.TRIAGE_OUTLINE_DEPTH) and its own scope text, given the *confirmed* facts only. The
   answer is a verdict (applies | check | not_applicable), a reason, the facts used and the
   sections to read. Rule enforced in code: "not_applicable" needs a verbatim quote found in the
   document's scope text, otherwise it becomes "check" (an exclusion is never silent).
   Section choices vary between runs (experiment E4), so sections are stored and shown as a
   reading list, never as verdicts. Re-running replaces the decisions of each document.
4. **Gaps** (`find_gaps`): one call lists the regulations the project needs that the library lacks.
5. **Review** (`set_review`, no model): the user's own work on the dossier. Each section of the
   reading list is marked "complies", "action" (needs action) or "not_relevant", with a note;
   a document marked "to check" gets the user's call ("applies" / "not_relevant"), which
   overrides the model's verdict on the page, in the report and in Ask's search. Reviews are
   kept when the analysis is redone (a section that leaves the reading list keeps its review).
6. **Compliance check** (`start_check`, paid, per document on request): one call per section of
   the reading list, in parallel, gives the section's requirements that concern the project and,
   for each, whether the project's documents show it is met. Rules enforced in code: a
   requirement needs a regulation quote found in the section's text (otherwise it is dropped);
   "complies" / "does_not_comply" need a quote found in the project's documents (otherwise it
   becomes "missing_data"). The result is a *suggestion* for the user's mark, never the mark itself.
7. **What changed** (`set_fact`): changing a fact records a change and re-runs the triage with
   each document's previous decision as an anchor (so only what the fact affects moves); the
   decisions before and after are compared and stored as the change's diff.

Every model call is written to the cost ledger (account "user", with project and run id). Long
work runs as a run (runs.py) with progress events. Facts, reasons and gaps are written by the
model in the visitor's language at analysis time.

This module never imports rulebook.web. The printable report is in dossier_report.py.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from rulebook import app_settings, costs, db, i18n, library, llm, runs, settings

# Decisive facts, in display order. Labels and questions: dossier.fact_<key> / dossier.q_<key>.
FACT_KEYS = (
    "use",                  # main use(s): office, housing, café …
    "works",                # new building | renovation | extension | change of use
    "built_area_m2",
    "floors_above",
    "floors_below",
    "evacuation_height_m",  # decides stairs, fire brigade access, dry riser …
    "occupancy",
    "structure",            # reinforced concrete, steel, timber, masonry
    "car_park",
    "dwellings",
    "protected_building",   # heritage protection
    "poum_zone",            # urban planning zone (clau) of the plot
    "licence_date",         # decides which edition of a rule applies
)
FACT_HINTS = {  # Told to the extraction model.
    "use": "main use(s) of the building or premises",
    "works": "new building, renovation, extension or change of use",
    "built_area_m2": "gross built floor area in m2",
    "floors_above": "number of floors above ground (ground floor included)",
    "floors_below": "number of floors below ground",
    "evacuation_height_m": "evacuation height in m (height of the highest floor above the exit level)",
    "occupancy": "number of occupants",
    "structure": "structural material(s)",
    "car_park": "car park and its number of spaces, or none",
    "dwellings": "number of dwellings, or none",
    "protected_building": "whether the building is heritage-protected",
    "poum_zone": "urban planning zone (clau) of the plot in the municipal plan",
    "licence_date": "date of the building licence application",
}
VERDICTS = ("applies", "check", "not_applicable")
REGION_LABELS = {"es/ct": "dossier.catalonia"}  # Jurisdictions offered for new projects (Catalonia only).
MIN_QUOTE_CHARS = 15  # A shorter "exclusion quote" proves nothing.
CONTEXT_SECTIONS_PER_DOCUMENT = 25  # Sections listed per document in the Ask agent's context.
DEMO_FILE = settings.PROJECT_ROOT / "samples" / "demo_project.json"
SECTION_STATUSES = ("complies", "action", "not_relevant")  # '' = still to review
DOCUMENT_CALLS = ("applies", "not_relevant")  # the user's call on a "to check" document
MAX_REVIEW_NOTE = 2000  # characters of a review note
CHECK_STATUSES = ("complies", "does_not_comply", "missing_data")  # of one requirement
SUGGESTED_MARK = {"complies": "complies", "action": "action", "not_relevant": "not_relevant"}  # "missing_data": none


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------- projects


def project(project_id: int) -> dict | None:
    """The projects row as a dict, or None."""
    with db.app() as con:
        row = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return dict(row) if row else None


def projects_for(owner_id: int | None, session_id: str | None) -> list[dict]:
    """The projects of a user (by id) or of an anonymous session, most recently updated first."""
    with db.app() as con:
        if owner_id is not None:
            rows = con.execute("SELECT * FROM projects WHERE owner_id=? ORDER BY updated_at DESC", (owner_id,))
        else:
            rows = con.execute("SELECT * FROM projects WHERE session_id=? AND owner_id IS NULL ORDER BY updated_at DESC",
                               (session_id,))
        return [dict(r) for r in rows.fetchall()]


def jurisdictions(lang: str) -> list[tuple[str, str]]:
    """(path, label) of the locations a project can be in: every Catalan jurisdiction of the library.

    "es/ct/terrassa" → "Terrassa (Catalunya)", "es/ct" → "Catalunya (other municipality)".
    Most specific first.
    """
    paths = sorted({c.jurisdiction for c in library.corpora()}, key=lambda p: (-p.count("/"), p))
    result = []
    for path in paths:
        region = next((r for r in REGION_LABELS if path == r or path.startswith(r + "/")), None)
        if region is None:
            continue
        region_name = i18n.t(REGION_LABELS[region], lang)
        if path == region:
            result.append((path, i18n.t("dossier.other_municipality", lang, region=region_name)))
        else:
            town = path.rsplit("/", 1)[-1].replace("_", " ").title()
            result.append((path, f"{town} ({region_name})"))
    return result


def file_text(file_name: str, data: bytes) -> str:
    """Text of an uploaded project file (PDF through PyMuPDF; .txt/.md as UTF-8).

    "" for a damaged PDF or one without a text layer (a scan): the pages say so to the user.
    """
    if file_name.lower().endswith(".pdf"):
        import pymupdf

        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                return "\n".join(page.get_text() for page in pdf).strip()
        except Exception:  # noqa: BLE001 — not a readable PDF
            return ""
    return data.decode("utf-8", errors="replace").strip()


def create_project(owner_id: int | None, session_id: str | None, name: str, brief: str, jurisdiction: str,
                   files: list[tuple[str, bytes]] = ()) -> int:
    """Store a new project with its files' text; every decisive fact starts missing."""
    now = _now()
    with db.app() as con:
        project_id = con.execute(
            "INSERT INTO projects (owner_id, session_id, name, brief, jurisdiction, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (owner_id, None if owner_id is not None else session_id, name.strip(), brief.strip(), jurisdiction, now, now),
        ).lastrowid
        for file_name, data in files:
            con.execute("INSERT INTO project_files (project_id, file_name, text, added_at) VALUES (?,?,?,?)",
                        (project_id, file_name, file_text(file_name, data), now))
        con.executemany("INSERT INTO facts (project_id, key, value, source, updated_at) VALUES (?,?,'','brief',?)",
                        [(project_id, key, now) for key in FACT_KEYS])
    return project_id


def project_files(project_id: int) -> list[dict]:
    """File names and text of a project's files."""
    with db.app() as con:
        return [dict(r) for r in con.execute("SELECT id, file_name, text FROM project_files WHERE project_id=? ORDER BY id",
                                             (project_id,))]


def update_project(project_id: int, name: str, brief: str) -> bool:
    """Change the name and brief. True if the brief changed (the facts may need reading again)."""
    old = project(project_id) or {}
    with db.app() as con:
        con.execute("UPDATE projects SET name=?, brief=?, updated_at=? WHERE id=?",
                    (name.strip() or old.get("name", ""), brief.strip(), _now(), project_id))
    return brief.strip() != (old.get("brief") or "").strip()


def add_files(project_id: int, files: list[tuple[str, bytes]]) -> list[str]:
    """Add files to a project; returns the names of those with no readable text (e.g. scanned PDFs)."""
    empty = []
    with db.app() as con:
        for file_name, data in files:
            text = file_text(file_name, data)
            if not text.strip():
                empty.append(file_name)
            con.execute("INSERT INTO project_files (project_id, file_name, text, added_at) VALUES (?,?,?,?)",
                        (project_id, file_name, text, _now()))
        _touch(con, project_id)
    return empty


def remove_file(project_id: int, file_id: int) -> None:
    """Remove one file of the project (its text no longer reaches the analysis or the check)."""
    with db.app() as con:
        con.execute("DELETE FROM project_files WHERE id=? AND project_id=?", (file_id, project_id))
        _touch(con, project_id)


def delete_project(project_id: int) -> None:
    """Delete a project and its dossier. Its conversations stay, no longer bound to it; its costs
    stay in the ledger (they count against the spending limit)."""
    with db.app() as con:
        con.execute("UPDATE conversations SET project_id=NULL WHERE project_id=?", (project_id,))
        con.execute("DELETE FROM projects WHERE id=?", (project_id,))


def source_text(project_id: int) -> str:
    """The brief and the files' text, as given to the fact extraction (capped)."""
    parts = [(project(project_id) or {}).get("brief", "")]
    parts += [f"--- {f['file_name']} ---\n{f['text']}" for f in project_files(project_id)]
    return "\n\n".join(x for x in parts if x.strip())[: settings.MAX_PROJECT_INPUT_CHARS]


def _touch(con, project_id: int) -> None:
    con.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now(), project_id))


# --------------------------------------------------------------------------- facts


def facts(project_id: int) -> dict[str, dict]:
    """key → fact row (dict), in FACT_KEYS order."""
    with db.app() as con:
        rows = {r["key"]: dict(r) for r in con.execute("SELECT * FROM facts WHERE project_id=?", (project_id,))}
    return {key: rows.get(key) or {"key": key, "value": "", "source": "brief", "quote": "", "confirmed": 0}
            for key in FACT_KEYS}


def normalise(text: str) -> str:
    """Text for verbatim comparison: quotes and dashes unified, words rejoined across line-break
    hyphens, whitespace collapsed, lower case."""
    text = unicodedata.normalize("NFKC", text or "").replace("\u00ad", "")
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)
    for old, new in (("“", '"'), ("”", '"'), ("«", '"'), ("»", '"'), ("‘", "'"), ("’", "'"), ("–", "-"), ("—", "-")):
        text = text.replace(old, new)
    return re.sub(r"\s+", " ", text).strip().lower()


def quote_found(quote: str, source: str, min_chars: int = MIN_QUOTE_CHARS) -> bool:
    """True if `quote` appears word for word in `source` (pieces around "…" each, in order)."""
    pieces = [p.strip(" \"'.,;:") for p in re.split(r"…|\.\.\.", normalise(quote))]
    pieces = [p for p in pieces if p]
    if not pieces or sum(len(p) for p in pieces) < min_chars:
        return False
    haystack, position = normalise(source), 0
    for piece in pieces:
        found = haystack.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    return True


def _call(prompt: str, project_id: int, run: runs.Run | None, max_tokens: int = 4000) -> dict:
    """One JSON model call, recorded in the ledger. Retries once if the reply is not JSON."""
    for attempt in range(2):
        reply = llm.get().chat(settings.DOSSIER_MODEL, [{"role": "user", "content": prompt}], json_output=True,
                               max_tokens=max_tokens)
        costs.record(reply.usage, owner_id=run.owner_id if run else None, session_id=run.session_id if run else None,
                     account="user", run_id=run.id if run else None, project_id=project_id)
        try:
            data = reply.json()
            if not isinstance(data, dict):
                raise ValueError("the reply is JSON but not an object")
            return data
        except ValueError:  # json.JSONDecodeError is a ValueError too
            if attempt:
                raise
    return {}


FACTS_PROMPT = """You extract the decisive facts of a building project from its brief, for an architect who must find which building regulations apply.

Facts to extract (key: meaning):
{keys}

Rules:
- "value": short, in {language}; numbers as plain numbers (e.g. 4000, 5). Empty "" if the source does not say it.
- "quote": the exact words of the source the value comes from, copied character for character (keep its language). Empty "" if the value is your inference rather than stated.
- Never guess numbers that are not stated or directly computable from the source.
Reply with JSON only: {{"facts": {{"<key>": {{"value": "...", "quote": "..."}}, ...}}}}

# Source
{source}"""


def extract_facts(project_id: int, lang: str, run: runs.Run | None = None) -> dict[str, dict]:
    """One model call: facts from the brief and files. Quoted facts are confirmed; inferred ones not.

    Facts the user already set (source "user") are kept as they are.
    """
    source = source_text(project_id)
    keys = "\n".join(f"- {key}: {FACT_HINTS[key]}" for key in FACT_KEYS)
    data = _call(FACTS_PROMPT.format(keys=keys, language=i18n.language_name(lang), source=source), project_id, run)
    found = data.get("facts") or {}
    if not isinstance(found, dict):  # e.g. a list: nothing usable, every fact stays as it was
        found = {}
    now = _now()
    with db.app() as con:
        for key in FACT_KEYS:
            item = found.get(key) or {}
            if not isinstance(item, dict):
                item = {"value": item}
            value = str(item.get("value") or "").strip()
            quote = str(item.get("quote") or "").strip()
            quoted = bool(value and quote and quote_found(quote, source, min_chars=3))
            con.execute(
                "INSERT INTO facts (project_id, key, value, source, quote, confirmed, updated_at) VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(project_id, key) DO UPDATE SET value=excluded.value, source=excluded.source,"
                " quote=excluded.quote, confirmed=excluded.confirmed, updated_at=excluded.updated_at"
                " WHERE facts.source != 'user'",
                (project_id, key, value, "brief", quote if quoted else "", int(quoted), now),
            )
        _touch(con, project_id)
    return facts(project_id)


# --------------------------------------------------------------------------- triage

TRIAGE_PROMPT = """You are a compliance engineer for building projects in Spain. Decide whether this regulation document applies to the project, and which of its sections the project team must read.

Rules:
- "verdict": "applies" if the project must comply with the document or part of it.
- "not_applicable" ONLY if the document's own scope text (below) excludes this project. Then copy into "quote" the exact sentence of the scope text that excludes it, character for character. Without such a sentence, use "check".
- "check" if it may apply but depends on an unknown or unconfirmed fact, or the scope is unclear.
- "reason": one sentence in {language}, naming the project facts that decide.
- "facts_used": the keys of the project facts the verdict depends on.
- "sections": ids of the sections the project must read (for "applies" or "check"), written as in the outline, e.g. "S123" (not the section's own numbering). Leave out sections about other uses, building types or situations the facts exclude. When unsure, include the section.
Reply with JSON only: {{"verdict": "applies" | "check" | "not_applicable", "reason": "...", "quote": "...", "facts_used": ["..."], "sections": ["S123", ...]}}

# Project facts (confirmed)
{facts}

# Facts not known yet
{unknown}
{previous}
# Document: {title}
Corpus: {corpus}

## Scope text of the document
{scope}

## Outline (id · first page · title)
{outline}"""

PREVIOUS_BLOCK = """
# Previous decision for this document
It was made before this change of a fact: {change}.
Verdict: {verdict}. Reason: {reason}. Sections: {sections}
Keep the previous decision and sections unless the changed fact affects them.
"""


def _facts_block(project_id: int) -> tuple[str, str]:
    """(confirmed facts, unknown or unconfirmed fact keys) as lines for the prompts.

    Only confirmed facts reach the triage (red-team rule: no raw brief, nothing unconfirmed)."""
    p = project(project_id) or {}
    location = dict(jurisdictions("en")).get(p.get("jurisdiction", ""), p.get("jurisdiction", ""))
    known, unknown = [f"- location: {location}"] if location else [], []
    for key, fact in facts(project_id).items():
        if fact["value"] and fact["confirmed"]:
            known.append(f"- {key}: {fact['value']}")
        else:
            unknown.append(f"- {key}")
    return "\n".join(known) or "(none)", "\n".join(unknown) or "(none)"


def _outline_text(items: list[dict]) -> str:
    return "\n".join(f"{'  ' * (n['depth'] - 1)}S{n['id']} · p{n['page_start']} · {n['title'][:120]}" for n in items) \
        or "(no sections recognised)"


def _section_id(value) -> int | None:
    """Node id from an outline id "S123"; anything else (e.g. the section's own number "1") is None."""
    match = re.fullmatch(r"\s*[Ss](\d+)\s*", str(value))
    return int(match.group(1)) if match else None


def triage_document(project_id: int, document: dict, corpus_label: str, lang: str, run: runs.Run | None = None,
                    previous: dict | None = None, change: str = "") -> dict:
    """Decide one document: {verdict, reason, quote, facts_used, sections}. Enforces the quoted-exclusion rule."""
    known, unknown = _facts_block(project_id)
    items = library.outline(document["id"], settings.TRIAGE_OUTLINE_DEPTH)
    scope = library.scope_text(document["id"])
    previous_text = ""
    if previous:
        previous_text = PREVIOUS_BLOCK.format(change=change or "-", verdict=previous["verdict"],
                                              reason=previous["reason"],
                                              sections=", ".join(f"S{s}" for s in previous["sections"]) or "none")
    prompt = TRIAGE_PROMPT.format(language=i18n.language_name(lang), facts=known, unknown=unknown, previous=previous_text,
                                  title=document["title"], corpus=corpus_label, scope=scope or "(none)",
                                  outline=_outline_text(items))
    try:
        data = _call(prompt, project_id, run)
    except ValueError:  # no usable answer twice: the document stays "to check", never silently dropped
        return {"verdict": "check", "reason": i18n.t("dossier.triage_failed", lang), "quote": "", "facts_used": [],
                "sections": [n["id"] for n in items if n["depth"] == 1]}
    verdict = str(data.get("verdict") or "check").strip().lower().replace(" ", "_")
    verdict = {"yes": "applies", "no": "not_applicable", "to_check": "check"}.get(verdict, verdict)
    if verdict not in VERDICTS:
        verdict = "check"
    reason = str(data.get("reason") or "").strip()
    quote = str(data.get("quote") or "").strip()
    if verdict == "not_applicable" and not quote_found(quote, scope):
        verdict = "check"  # An exclusion without the document's own words is not an exclusion.
        reason = f"{reason} {i18n.t('dossier.unquoted_exclusion', lang)}".strip()
    if verdict != "not_applicable":
        quote = ""
    valid = {n["id"] for n in items}
    chosen = data.get("sections") or []
    sections = [] if verdict == "not_applicable" else [
        s for s in dict.fromkeys(_section_id(x) for x in (chosen if isinstance(chosen, list) else [])) if s in valid]
    used_raw = data.get("facts_used") or []
    used = [k for k in dict.fromkeys(used_raw if isinstance(used_raw, list) else []) if isinstance(k, str) and k in FACT_KEYS]
    return {"verdict": verdict, "reason": reason, "quote": quote, "facts_used": used, "sections": sections}


def save_decision(project_id: int, document_id: str, decision: dict, run_id: str | None) -> None:
    """Replace every decision of one document (the whole document, node 0, and its sections)."""
    now = _now()
    with db.app() as con:
        con.execute("DELETE FROM decisions WHERE project_id=? AND document_id=?", (project_id, document_id))
        con.execute(
            "INSERT INTO decisions (project_id, document_id, node_id, verdict, reason, quote, facts_used, run_id, decided_at)"
            " VALUES (?,?,0,?,?,?,?,?,?)",
            (project_id, document_id, decision["verdict"], decision["reason"], decision["quote"],
             json.dumps(decision["facts_used"]), run_id, now),
        )
        con.executemany(
            "INSERT INTO decisions (project_id, document_id, node_id, verdict, facts_used, run_id, decided_at)"
            " VALUES (?,?,?,'applies','[]',?,?)",
            [(project_id, document_id, node_id, run_id, now) for node_id in decision["sections"]],
        )


def decisions(project_id: int) -> dict[str, dict]:
    """document_id → {verdict, reason, quote, facts_used, sections: [node ids], run_id}."""
    result: dict[str, dict] = {}
    with db.app() as con:
        rows = con.execute("SELECT * FROM decisions WHERE project_id=? ORDER BY document_id, node_id",
                           (project_id,)).fetchall()
    for r in rows:
        entry = result.setdefault(r["document_id"], {"sections": []})
        if r["node_id"] == 0:
            entry.update(verdict=r["verdict"], reason=r["reason"], quote=r["quote"],
                         facts_used=json.loads(r["facts_used"]), run_id=r["run_id"])
        else:
            entry["sections"].append(r["node_id"])
    return {k: v for k, v in result.items() if "verdict" in v}


def documents_in_scope(project_id: int) -> list[tuple[dict, str]]:
    """(document, corpus name) of every document in the project's corpora."""
    p = project(project_id)
    corpora = library.corpora_for(p["jurisdiction"]) if p else []
    names = {c.id: c.name for c in corpora}
    return [(d, names.get(d["corpus_id"], d["corpus_id"])) for d in library.documents([c.id for c in corpora])]


def triage(project_id: int, lang: str, run: runs.Run | None = None, change: str = "") -> dict[str, dict]:
    """Triage every document in scope, in parallel; each result is stored as soon as it arrives
    (re-running is idempotent per document). With `change` (a fact change), each document's
    previous decision is given as an anchor. Decisions of documents out of scope are removed."""
    docs = documents_in_scope(project_id)
    existing = decisions(project_id)
    before = existing if change else {}  # anchors only after a fact change
    run_id = run.id if run else None
    total = len(docs)

    def progress(done: int) -> None:
        if run:
            run.emit("progress", done=done, total=total, text=i18n.t("dossier.progress_triage", lang, done=done, total=total))

    def one(document: dict, corpus: str) -> dict:
        decision = triage_document(project_id, document, corpus, lang, run, before.get(document["id"]), change)
        save_decision(project_id, document["id"], decision, run_id)
        return decision

    progress(0)
    errors: list[Exception] = []
    with ThreadPoolExecutor(settings.TRIAGE_PARALLEL_CALLS) as pool:
        futures = {pool.submit(one, d, c): d for d, c in docs}
        for done, future in enumerate(as_completed(futures), 1):
            document = futures[future]
            try:
                decision = future.result()
            except Exception as error:  # noqa: BLE001 — e.g. one request timed out
                errors.append(error)
                decision = existing.get(document["id"])  # keep the earlier decision as it was
                if decision is None:  # never decided: "to check", never silently dropped
                    decision = {"verdict": "check", "reason": i18n.t("dossier.triage_failed", lang), "quote": "",
                                "facts_used": [], "sections": []}
                    save_decision(project_id, document["id"], decision, run_id)
            progress(done)
            if run:
                run.emit("decision", document_id=document["id"], title=document["title"], verdict=decision["verdict"])
    if docs and len(errors) == len(docs):
        raise errors[0]  # nothing worked (no key, service down): the run fails and can be retried
    in_scope = {d["id"] for d, _ in docs}
    with db.app() as con:
        stale = [r[0] for r in con.execute("SELECT DISTINCT document_id FROM decisions WHERE project_id=?", (project_id,))
                 if r[0] not in in_scope]
        con.executemany("DELETE FROM decisions WHERE project_id=? AND document_id=?", [(project_id, s) for s in stale])
        _touch(con, project_id)
    return decisions(project_id)


# --------------------------------------------------------------------------- gaps

GAPS_PROMPT = """Project facts:
{facts}

The regulation library contains only these documents for this project's location:
{titles}

List the regulations this project will certainly have to comply with that NO document of the library covers (other laws, decrees, regulations). Only real regulations of Spain, Catalonia or the municipality that are in force today: never one that has been repealed or replaced (e.g. the EHE-08 was replaced by the Código Estructural, RD 470/2021). Leave out anything you cannot name precisely.
"topic" in {language}, short; "regulation" is the official name or number (required).
Reply with JSON only: {{"gaps": [{{"topic": "...", "regulation": "..."}}]}}"""


def find_gaps(project_id: int, lang: str, run: runs.Run | None = None) -> list[dict]:
    """One model call: regulations the project needs that the library lacks. Replaces the gaps."""
    known, _ = _facts_block(project_id)
    titles = "\n".join(f"- {d['title']}" for d, _ in documents_in_scope(project_id)) or "(none)"
    data = _call(GAPS_PROMPT.format(facts=known, titles=titles, language=i18n.language_name(lang)), project_id, run)
    raw = data.get("gaps") or []
    items = [g for g in (raw if isinstance(raw, list) else [])  # a gap without a named regulation helps nobody
             if isinstance(g, dict) and str(g.get("topic") or "").strip() and str(g.get("regulation") or "").strip()]
    with db.app() as con:
        con.execute("DELETE FROM gaps WHERE project_id=?", (project_id,))
        con.executemany("INSERT INTO gaps (project_id, topic, regulation, run_id) VALUES (?,?,?,?)",
                        [(project_id, str(g["topic"]), str(g.get("regulation") or ""), run.id if run else None)
                         for g in items])
    return gaps(project_id)


def gaps(project_id: int) -> list[dict]:
    """The regulations the library lacks, as the last analysis found them."""
    with db.app() as con:
        return [dict(r) for r in con.execute("SELECT * FROM gaps WHERE project_id=? ORDER BY id", (project_id,))]


# --------------------------------------------------------------------------- analysis runs


def analyse(project_id: int, lang: str, run: runs.Run | None = None, extract: bool = True,
            change_id: int | None = None) -> dict:
    """The whole job: facts (if `extract`), triage, gaps. With `change_id`, the change's diff is stored."""
    change = ""
    if change_id is not None:
        with db.app() as con:
            row = con.execute("SELECT * FROM changes WHERE id=?", (change_id,)).fetchone()
        change = f"{row['fact_key']}: '{row['old_value']}' → '{row['new_value']}'"
    before = decisions(project_id)

    def status(key: str) -> None:
        if run:
            run.emit("status", text=i18n.t(key, lang))

    if extract:
        status("dossier.status_facts")
        extract_facts(project_id, lang, run)
    status("dossier.status_triage")
    after = triage(project_id, lang, run, change)
    status("dossier.status_gaps")
    find_gaps(project_id, lang, run)
    if change_id is not None:
        with db.app() as con:
            con.execute("UPDATE changes SET diff=? WHERE id=?", (json.dumps(diff(before, after), ensure_ascii=False),
                                                                 change_id))
    return {"project_id": project_id, **{v: sum(1 for d in after.values() if d["verdict"] == v) for v in VERDICTS}}


def start_analysis(project_id: int, lang: str, owner_id: int | None, session_id: str | None, extract: bool = True,
                   change_id: int | None = None, wait: bool = False) -> str:
    """Start the analysis as a run (kind "analyse"); returns the run id."""
    return runs.start("analyse", lambda run: analyse(project_id, lang, run, extract, change_id),
                      owner_id=owner_id, session_id=session_id, project_id=project_id, wait=wait)


def _active(project_id: int, kind: str) -> str | None:
    """Id of the run of this kind still working on the project, if any."""
    with db.app() as con:
        row = con.execute("SELECT id FROM runs WHERE project_id=? AND kind=? AND status='running'"
                          " ORDER BY created_at DESC LIMIT 1", (project_id, kind)).fetchone()
    return row["id"] if row else None


def active_run(project_id: int) -> str | None:
    """Id of the analysis run still working on this project, if any."""
    return _active(project_id, "analyse")


def last_run(project_id: int) -> dict | None:
    """The latest analysis run of the project with its cost (runs row + "cost")."""
    with db.app() as con:
        row = con.execute("SELECT * FROM runs WHERE project_id=? AND kind='analyse' ORDER BY created_at DESC LIMIT 1",
                          (project_id,)).fetchone()
        if not row:
            return None
        cost = con.execute("SELECT SUM(cost) FROM ledger WHERE run_id=?", (row["id"],)).fetchone()[0]
    return {**dict(row), "cost": cost}


# --------------------------------------------------------------------------- fact changes


def set_fact(project_id: int, key: str, value: str, lang: str, owner_id: int | None, session_id: str | None,
             wait: bool = False) -> str | None:
    """The user sets, edits or confirms a fact (it becomes confirmed, source "user").

    If that changes what the triage sees (confirmed values) and the project has an analysis, a
    change is recorded and the triage re-run; returns that run's id, else None.
    """
    if key not in FACT_KEYS:
        raise KeyError(key)
    value = value.strip()
    old = facts(project_id)[key]
    with db.app() as con:
        con.execute(
            "INSERT INTO facts (project_id, key, value, source, quote, confirmed, updated_at) VALUES (?,?,?,'user',?,1,?)"
            " ON CONFLICT(project_id, key) DO UPDATE SET value=excluded.value, source='user', confirmed=1,"
            " quote=excluded.quote, updated_at=excluded.updated_at",
            (project_id, key, value, old["quote"] if old["value"] == value else "", _now()),
        )
        _touch(con, project_id)
    seen_before = old["value"] if old["confirmed"] else ""
    if seen_before == value or not decisions(project_id):
        return None
    with db.app() as con:
        change_id = con.execute(
            "INSERT INTO changes (project_id, fact_key, old_value, new_value, created_at) VALUES (?,?,?,?,?)",
            (project_id, key, seen_before, value, _now())).lastrowid
    return start_analysis(project_id, lang, owner_id, session_id, extract=False, change_id=change_id, wait=wait)


def diff(before: dict[str, dict], after: dict[str, dict]) -> list[dict]:
    """Decisions that changed: a document's verdict, or a section added to / removed from its reading list.

    Entries: {document_id, node_id (0 = document), title, before, after, reason}; before/after are
    verdicts, "" when the decision did not exist.
    """
    entries = []
    for document_id in sorted(set(before) | set(after)):
        b, a = before.get(document_id) or {}, after.get(document_id) or {}
        old_sections, new_sections = set(b.get("sections", [])), set(a.get("sections", []))
        if b.get("verdict") == a.get("verdict") and old_sections == new_sections:
            continue
        titles = {n["id"]: n["title"] for n in library.outline(document_id, settings.TRIAGE_OUTLINE_DEPTH)}
        if b.get("verdict") != a.get("verdict"):
            entries.append({"document_id": document_id, "node_id": 0,
                            "title": (library.document(document_id) or {}).get("title", document_id),
                            "before": b.get("verdict", ""), "after": a.get("verdict", ""), "reason": a.get("reason", "")})
        for node_id in sorted(old_sections ^ new_sections):
            entries.append({"document_id": document_id, "node_id": node_id, "title": titles.get(node_id, str(node_id)),
                            "before": "applies" if node_id in old_sections else "",
                            "after": "applies" if node_id in new_sections else "", "reason": ""})
    return entries


def changes(project_id: int) -> list[dict]:
    """Fact changes, newest first, with their diff parsed."""
    with db.app() as con:
        rows = con.execute("SELECT * FROM changes WHERE project_id=? ORDER BY id DESC", (project_id,)).fetchall()
    return [{**dict(r), "diff": json.loads(r["diff"])} for r in rows]


# --------------------------------------------------------------------------- the user's review


def reviews(project_id: int) -> dict[tuple[str, int], dict]:
    """(document_id, node_id) → {status, note, updated_at}; node_id 0 is the document."""
    with db.app() as con:
        rows = con.execute("SELECT * FROM reviews WHERE project_id=?", (project_id,)).fetchall()
    return {(r["document_id"], r["node_id"]): {"status": r["status"], "note": r["note"], "updated_at": r["updated_at"]}
            for r in rows}


def set_review(project_id: int, document_id: str, node_id: int, status: str | None = None,
               note: str | None = None) -> None:
    """Mark a section (node_id > 0) or a "to check" document (node_id 0); None leaves a value as it is.

    Raises ValueError for a status that does not fit, or a section that is not on the document's
    reading list (or a document the dossier does not hold).
    """
    decision = decisions(project_id).get(document_id)
    if decision is None or (node_id and node_id not in decision["sections"]):
        raise ValueError("not in this dossier")
    allowed = SECTION_STATUSES if node_id else DOCUMENT_CALLS
    if status is not None and status not in ("", *allowed):
        raise ValueError(f"unknown status {status!r}")
    current = reviews(project_id).get((document_id, node_id), {"status": "", "note": ""})
    status = current["status"] if status is None else status
    note = current["note"] if note is None else note.strip()[:MAX_REVIEW_NOTE]
    _save_reviews(project_id, document_id, {node_id: (status, note)})


def toggle_review(project_id: int, document_id: str, node_id: int, status: str) -> None:
    """Mark a section, or clear its mark when it already has this one (clicking a mark again)."""
    current = reviews(project_id).get((document_id, node_id), {}).get("status", "")
    set_review(project_id, document_id, node_id, "" if status == current else status)


def mark_rest(project_id: int, document_id: str, status: str) -> int:
    """Give every section of the document still to review this mark; returns how many."""
    if status not in SECTION_STATUSES:
        raise ValueError(f"unknown status {status!r}")
    decision = decisions(project_id).get(document_id)
    if decision is None:
        raise ValueError("not in this dossier")
    marks = reviews(project_id)
    todo = {n: (status, marks.get((document_id, n), {}).get("note", "")) for n in decision["sections"]
            if not marks.get((document_id, n), {}).get("status")}
    _save_reviews(project_id, document_id, todo)
    return len(todo)


def accept_suggestions(project_id: int, document_id: str) -> int:
    """Turn the check's suggestions into marks, for the sections of the document still to review.

    "Data missing" suggests no mark and is left to the user. Returns how many sections were marked."""
    decision = decisions(project_id).get(document_id)
    if decision is None:
        raise ValueError("not in this dossier")
    marks, found = reviews(project_id), checks(project_id)
    todo = {}
    for node_id in decision["sections"]:
        mark = (found.get((document_id, node_id)) or {}).get("mark")
        current = marks.get((document_id, node_id), {})
        if mark and not current.get("status"):
            todo[node_id] = (mark, current.get("note", ""))
    _save_reviews(project_id, document_id, todo)
    return len(todo)


def _save_reviews(project_id: int, document_id: str, items: dict[int, tuple[str, str]]) -> None:
    """Write node_id → (status, note) in one transaction; a review with neither is deleted."""
    if not items:
        return
    now = _now()
    with db.app() as con:
        for node_id, (status, note) in items.items():
            if not status and not note:
                con.execute("DELETE FROM reviews WHERE project_id=? AND document_id=? AND node_id=?",
                            (project_id, document_id, node_id))
            else:
                con.execute("INSERT INTO reviews (project_id, document_id, node_id, status, note, updated_at) "
                            "VALUES (?,?,?,?,?,?) ON CONFLICT (project_id, document_id, node_id) "
                            "DO UPDATE SET status=excluded.status, note=excluded.note, updated_at=excluded.updated_at",
                            (project_id, document_id, node_id, status, note, now))
        _touch(con, project_id)


def _effective(verdict: str, call: str) -> str:
    """The verdict shown: the user's call on a "to check" document wins over the model's."""
    if verdict == "check" and call in DOCUMENT_CALLS:
        return "applies" if call == "applies" else "not_applicable"
    return verdict


# --------------------------------------------------------------------------- compliance check (paid)

CHECK_PROMPT = """You check whether a building project meets one section of a regulation. An architect will review your answer.

# Regulation: {title}
# Section: {section}
{section_text}

# The project's documents (brief and files)
{project}

Task: list the concrete requirements of THIS section that concern this project. Leave out definitions, scope statements, and requirements for other uses, building types or situations this project does not have. At most {max_requirements}, the most important first. For each:
- "requirement": the requirement in one short sentence in {language}, with its figure if it has one.
- "regulation_quote": the exact words of the section that state it, copied character for character (keep their language), 5 to 30 words.
- "status": "complies" if the project's documents show it is met; "does_not_comply" if they show it is not met; "missing_data" if they do not say enough to tell.
- "project_quote": for complies or does_not_comply, the exact words of the project's documents that show it, copied character for character; "" for missing_data.
- "explanation": one sentence in {language}: why, or which data of the project is missing.
Never assume a value the project's documents do not state. If no requirement of this section concerns this project, return an empty list.
Reply with JSON only: {{"requirements": [{{"requirement": "...", "regulation_quote": "...", "status": "...", "project_quote": "...", "explanation": "..."}}]}}"""


def check_source(project_id: int) -> tuple[str, str]:
    """(the project's text given to the check, a hash of it): a check made against another text is stale."""
    text = source_text(project_id)[: settings.CHECK_PROJECT_CHARS]
    return text, hashlib.sha1(text.encode()).hexdigest()[:16]


def _check_parts(document_id: str, decision: dict | None) -> list[tuple[dict, list[int], int]]:
    """(outline node, the nodes of its own text, that text's length) for each section of the
    reading list worth checking. A section's own text leaves out its listed sub-sections (they
    are checked on their own), so nothing is sent twice. No text is read here."""
    if not decision:
        return []
    parts = library.own_parts(document_id, decision["sections"])
    return [(n, parts[n["id"]]["nodes"], parts[n["id"]]["chars"])
            for n in library.outline(document_id, settings.TRIAGE_OUTLINE_DEPTH)
            if n["id"] in parts and parts[n["id"]]["chars"] >= settings.CHECK_MIN_SECTION_CHARS]


def check_estimates(project_id: int, document_ids: list[str], model: str = settings.DOSSIER_MODEL) -> dict[str, dict]:
    """document_id → {sections, tokens, cost (None if prices are unknown)} of checking it, before running it.

    Calibrated on real checks (settings.CHECK_CHARS_PER_TOKEN, CHECK_OUTPUT_TOKENS); it errs on the high side."""
    decided = decisions(project_id)
    project_chars = len(check_source(project_id)[0])
    prices = costs.cached_price(model)  # page loads never wait for the price list
    result = {}
    for document_id in document_ids:
        parts = _check_parts(document_id, decided.get(document_id))
        chars = sum(min(size, settings.CHECK_SECTION_CHARS) + project_chars + len(CHECK_PROMPT) for _, _, size in parts)
        tokens_in = int(chars / settings.CHECK_CHARS_PER_TOKEN)
        tokens_out = settings.CHECK_OUTPUT_TOKENS * len(parts)
        cost = tokens_in * prices[0] + tokens_out * prices[1] if prices else None
        result[document_id] = {"sections": len(parts), "tokens": tokens_in + tokens_out, "cost": cost}
    return result


def _suggestion(requirements: list[dict]) -> str:
    """The mark a section's requirements suggest (the user decides)."""
    if not requirements:
        return "not_relevant"
    found = {r["status"] for r in requirements}
    if "does_not_comply" in found:
        return "action"
    if "missing_data" in found:
        return "missing_data"
    return "complies"


def check_section(project_id: int, document: dict, node: dict, section: str, project_text: str, lang: str,
                  run: runs.Run | None = None) -> dict:
    """One call: the requirements of one section (`node`, whose own text is `section`) and whether
    the project's documents (`project_text`) show they are met. Quotes are checked in code."""
    n = node
    prompt = CHECK_PROMPT.format(title=document["title"], section=" › ".join((library.node(n["id"]) or {}).get("path") or [n["title"]]),
                                 section_text=section, project=project_text or "(no text)",
                                 max_requirements=settings.CHECK_MAX_REQUIREMENTS, language=i18n.language_name(lang))
    data = _call(prompt, project_id, run, max_tokens=6000)
    raw = data.get("requirements") or []
    requirements = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict) or not str(r.get("requirement") or "").strip():
            continue
        quote = str(r.get("regulation_quote") or "").strip()
        if not quote_found(quote, section):
            continue  # a requirement the section does not state is not shown
        status = r.get("status") if r.get("status") in CHECK_STATUSES else "missing_data"
        evidence = str(r.get("project_quote") or "").strip()
        explanation = str(r.get("explanation") or "").strip()
        if status != "missing_data" and not quote_found(evidence, project_text, min_chars=4):
            status, evidence = "missing_data", ""  # a verdict without words of the project proves nothing
        requirements.append({"requirement": str(r["requirement"]).strip(), "regulation_quote": quote, "status": status,
                             "project_quote": evidence if status != "missing_data" else "", "explanation": explanation})
    return {"suggestion": _suggestion(requirements), "requirements": requirements[: settings.CHECK_MAX_REQUIREMENTS]}


def save_check(project_id: int, document_id: str, node_id: int, result: dict, source_hash: str,
               run_id: str | None) -> None:
    """Store (or replace) one section's check; `source_hash` tells later whether it is out of date."""
    with db.app() as con:
        con.execute("INSERT INTO checks (project_id, document_id, node_id, suggestion, requirements, source_hash, run_id,"
                    " checked_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (project_id, document_id, node_id) DO UPDATE SET"
                    " suggestion=excluded.suggestion, requirements=excluded.requirements,"
                    " source_hash=excluded.source_hash, run_id=excluded.run_id, checked_at=excluded.checked_at",
                    (project_id, document_id, node_id, result["suggestion"],
                     json.dumps(result["requirements"], ensure_ascii=False), source_hash, run_id, _now()))


def checks(project_id: int) -> dict[tuple[str, int], dict]:
    """(document_id, node_id) → {suggestion, mark (the review mark it suggests, None for missing
    data), requirements, source_hash, checked_at}."""
    with db.app() as con:
        rows = con.execute("SELECT * FROM checks WHERE project_id=?", (project_id,)).fetchall()
    return {(r["document_id"], r["node_id"]): {"suggestion": r["suggestion"], "mark": SUGGESTED_MARK.get(r["suggestion"]),
                                               "requirements": json.loads(r["requirements"]),
                                               "source_hash": r["source_hash"], "checked_at": r["checked_at"]}
            for r in rows}


def check_document(project_id: int, document_id: str, lang: str, run: runs.Run | None = None,
                   over_limit: Callable[[], bool] | None = None) -> dict:
    """Check every section of a document's reading list, in parallel; each result is saved as it
    arrives. Stops starting new calls when `over_limit()` says the spending limit is reached."""
    document = library.document(document_id) or {"title": document_id}
    parts = _check_parts(document_id, decisions(project_id).get(document_id))
    project_text, source_hash = check_source(project_id)
    total, done, skipped, errors = len(parts), 0, 0, []

    def one(part):
        if (run and run.cancelled) or (over_limit and over_limit()):
            return None
        node, ids, _ = part
        return check_section(project_id, document, node, library.nodes_text(ids, settings.CHECK_SECTION_CHARS),
                             project_text, lang, run)

    if run:
        run.emit("progress", done=0, total=total, text=i18n.t("dossier.check_progress", lang, title=document["title"],
                                                              done=0, total=total))
    with ThreadPoolExecutor(settings.TRIAGE_PARALLEL_CALLS) as pool:
        futures = {pool.submit(one, part): part for part in parts}
        for future in as_completed(futures):
            node = futures[future][0]
            try:
                result = future.result()
            except Exception as error:  # noqa: BLE001 — one section failed: the others are kept
                errors.append(error)
                result = None
            if result is None:
                skipped += 1
            else:
                save_check(project_id, document_id, node["id"], result, source_hash, run.id if run else None)
            done += 1
            if run:
                run.emit("progress", done=done, total=total,
                         text=i18n.t("dossier.check_progress", lang, title=document["title"], done=done, total=total))
    if parts and len(errors) == len(parts):
        raise errors[0]  # nothing worked (no key, service down): the run fails
    return {"project_id": project_id, "checked": total - skipped, "skipped": skipped}


def start_check(project_id: int, document_id: str, lang: str, owner_id: int | None, session_id: str | None,
                wait: bool = False) -> str:
    """Start the check of one document as a run (kind "check"); raises runs.Busy if one is running."""
    limit = app_settings.load()["spending_limit"]
    return runs.start("check", lambda run: check_document(project_id, document_id, lang, run,
                                                          lambda: costs.spent(owner_id, session_id) >= limit),
                      owner_id=owner_id, session_id=session_id, project_id=project_id, wait=wait)


def active_check(project_id: int) -> str | None:
    """Id of the check run still working on this project, if any."""
    return _active(project_id, "check")


# --------------------------------------------------------------------------- reading the dossier


def view(project_id: int) -> dict:
    """Everything the dossier page and the report show, with titles from the library.

    {project, facts, missing, unconfirmed, documents: {verdict: [doc]}, gaps, counts, review, analysed}, where
    doc = {id, anchor, title, corpus_id, verdict (the model's), call (the user's), reason, quote, facts_used,
    sections: [outline node + review], progress} (sections in document order), grouped by the
    effective verdict (`_effective`). `review` and each doc's `progress` count the sections of
    the documents that apply: {total, complies, action, not_relevant, pending, done, percent}.
    """
    groups: dict[str, list] = {v: [] for v in VERDICTS}
    section_count = 0
    marks = reviews(project_id)
    found = checks(project_id)
    _, current_hash = check_source(project_id)
    overall = _progress([])
    for document_id, d in decisions(project_id).items():
        doc = library.document(document_id) or {"title": document_id, "corpus_id": ""}
        chosen = set(d["sections"])
        sections = [{**n, "review": marks.get((document_id, n["id"]), {"status": "", "note": ""}),
                     "check": found.get((document_id, n["id"]))}
                    for n in library.outline(document_id, settings.TRIAGE_OUTLINE_DEPTH) if n["id"] in chosen]
        call = marks.get((document_id, 0), {}).get("status", "")
        verdict = _effective(d["verdict"], call)
        progress = _progress([s["review"]["status"] for s in sections])
        if verdict != "not_applicable":
            section_count += len(sections)
            overall = _progress([], add=(overall, progress))
        groups[verdict].append({"id": document_id, "anchor": _anchor(document_id), "title": doc["title"],
                                "corpus_id": doc.get("corpus_id", ""), "verdict": d["verdict"], "call": call,
                                "reason": d["reason"], "quote": d["quote"], "facts_used": d["facts_used"],
                                "sections": sections, "progress": progress,
                                "check": _check_summary(sections, current_hash)})
    for items in groups.values():
        items.sort(key=lambda x: (x["corpus_id"], x["title"]))
    all_facts, all_gaps = facts(project_id), gaps(project_id)
    return {
        "project": project(project_id),
        "facts": all_facts,
        "missing": [k for k, f in all_facts.items() if not f["value"]],
        "unconfirmed": [k for k, f in all_facts.items() if f["value"] and not f["confirmed"]],
        "documents": groups,
        "gaps": all_gaps,
        "counts": {**{v: len(groups[v]) for v in VERDICTS}, "sections": section_count, "gaps": len(all_gaps)},
        "review": overall,
        "analysed": any(groups.values()),
    }


def _check_summary(sections: list[dict], current_hash: str) -> dict:
    """What a document's card says about its check: {sections checked, stale, date, a count per
    suggestion, acceptable (sections still to review whose suggestion is a mark)}."""
    checked = [s["check"] for s in sections if s["check"]]
    return {"sections": len(checked),
            "stale": any(c["source_hash"] != current_hash for c in checked),
            "date": max((c["checked_at"] for c in checked), default="")[:10],
            "acceptable": sum(1 for s in sections if s["check"] and s["check"]["mark"] and not s["review"]["status"]),
            **{k: sum(1 for c in checked if c["suggestion"] == k)
               for k in ("complies", "action", "missing_data", "not_relevant")}}


def _anchor(document_id: str) -> str:
    """A short id for a document's element on the page (document ids hold spaces and slashes)."""
    return "d" + hashlib.sha1(document_id.encode()).hexdigest()[:10]


def _progress(statuses: list[str], add: tuple[dict, dict] | None = None) -> dict:
    """Counts of a list of section statuses, or the sum of two such counts."""
    keys = ("complies", "action", "not_relevant", "pending")
    if add:
        counts = {k: add[0][k] + add[1][k] for k in keys}
    else:
        counts = {k: sum(1 for s in statuses if (s or "pending") == k) for k in keys}
    total = sum(counts.values())
    done = counts["complies"] + counts["not_relevant"]  # reviewed with nothing left to do
    return {**counts, "total": total, "done": done, "reviewed": total - counts["pending"],
            "percent": round(100 * (total - counts["pending"]) / total) if total else 0}


def _effective_verdicts(project_id: int) -> dict[str, str]:
    """document_id → the verdict that counts (see `_effective`)."""
    marks = reviews(project_id)
    return {doc: _effective(d["verdict"], marks.get((doc, 0), {}).get("status", ""))
            for doc, d in decisions(project_id).items()}


def excluded_documents(project_id: int) -> set[str]:
    """Document ids excluded by their own scope or by the user's call (Ask does not search them)."""
    return {doc for doc, verdict in _effective_verdicts(project_id).items() if verdict == "not_applicable"}


def summary(project_id: int) -> dict:
    """{applies, check, not_applicable, sections}: the counts the project list shows, the same as
    `view`'s but without reading every outline. Sections are those of the documents not excluded
    that are still in the library."""
    decided = decisions(project_id)
    verdicts = _effective_verdicts(project_id)
    counts = {v: sum(1 for x in verdicts.values() if x == v) for v in VERDICTS}
    listed = [n for doc, v in verdicts.items() if v != "not_applicable" for n in decided[doc]["sections"]]
    counts["sections"] = len(library.existing_nodes(listed))
    return counts


def review_findings(v: dict) -> list[tuple[dict, dict]]:
    """(document, section) of a view's sections the user marked as needing action or wrote a note
    on, needs action first."""
    found = [(d, s) for verdict in ("applies", "check") for d in v["documents"][verdict] for s in d["sections"]
             if s["review"]["status"] == "action" or s["review"]["note"]]
    return sorted(found, key=lambda x: x[1]["review"]["status"] != "action")


def check_issues(v: dict) -> list[tuple[dict, dict, dict]]:
    """(document, section, requirement) of every requirement the check found not met, in a view."""
    return [(d, s, q) for verdict in ("applies", "check") for d in v["documents"][verdict] for s in d["sections"]
            if s["check"] for q in s["check"]["requirements"] if q["status"] == "does_not_comply"]


def context(project_id: int, lang: str) -> str:
    """Compact text for the Ask agent's system prompt; "" if the project has no analysis yet.

    Confirmed facts, unconfirmed and missing decisive facts, documents and sections that apply
    (titles + node ids), excluded documents with reason and quote, gaps. Sections are a reading
    list, not verdicts. The text is in English for the model (facts and reasons stay in the
    language they were recorded in), so `lang` does not change it today.
    """
    v = view(project_id)
    if not v["analysed"]:
        return ""
    p, f = v["project"], v["facts"]
    lines = [f"Project: {p['name']} (location {p['jurisdiction']}). Facts and reasons as recorded in the dossier.",
             "Confirmed facts: " + ("; ".join(f"{k}={x['value']}" for k, x in f.items() if x["value"] and x["confirmed"])
                                    or "none")]
    if v["unconfirmed"]:
        lines.append("Assumed, not confirmed: " + "; ".join(f"{k}={f[k]['value']}" for k in v["unconfirmed"]))
    if v["missing"]:
        lines.append("Decisive facts still missing (ask the user when they matter): " + ", ".join(v["missing"]))
    for verdict, heading in (("applies", "Documents that apply"), ("check", "Documents to check (may apply)")):
        if v["documents"][verdict]:
            lines.append(f"{heading}, with the sections to read [node id]:")
            for d in v["documents"][verdict]:
                lines.append(f"- {d['title']} [document {d['id']}]: {d['reason']}")
                if d["sections"]:  # capped: the context goes with every model round
                    shown = d["sections"][:CONTEXT_SECTIONS_PER_DOCUMENT]
                    more = len(d["sections"]) - len(shown)
                    lines.append("  sections: " + "; ".join(f"{s['title'][:60]} [{s['id']}]" for s in shown)
                                 + (f"; … and {more} more (search the document)" if more > 0 else ""))
    if v["documents"]["not_applicable"]:
        lines.append("Excluded documents (by their own scope, or by the user):")
        lines += [f"- {d['title']}: " + (f"{d['reason']} Quote: \"{d['quote']}\"" if d["call"] != "not_relevant"
                                         else "the user decided it does not apply.")
                  for d in v["documents"]["not_applicable"]]
    reviewed = review_findings(v)
    if reviewed:  # the user's own findings: needs-action items and notes
        lines.append("The user's review so far (sections marked as needing action, and notes):")
        for d, s in reviewed[:40]:
            note = s["review"]["note"][:200]
            lines.append(f"- {d['title']} › {s['title'][:60]} [{s['id']}]: {s['review']['status'] or 'to review'}"
                         + (f"; note: {note}" if note else ""))
    issues = check_issues(v)
    if issues:  # findings of the automatic check (suggestions, not yet confirmed by the user)
        lines.append("Automatic check: requirements the project's documents seem not to meet (unconfirmed):")
        lines += [f"- {d['title']} › {s['title'][:60]} [{s['id']}]: {q['requirement']} ({q['explanation'][:160]})"
                  for d, s, q in issues[:20]]
    if v["gaps"]:
        lines.append("Not in the library (say so if asked about these): "
                     + "; ".join(f"{g['topic']} ({g['regulation']})" for g in v["gaps"]))
    return "\n".join(lines)


# --------------------------------------------------------------------------- the demo project


def _pick(value, lang: str) -> str:
    """A snapshot text: a plain string, or {lang: text} (English otherwise)."""
    if isinstance(value, dict):
        return value.get(lang) or value.get(settings.DEFAULT_LANGUAGE) or next(iter(value.values()), "")
    return value or ""


def demo_available() -> bool:
    return DEMO_FILE.exists()


def demo_project_for(owner_id: int | None, session_id: str | None) -> int | None:
    """Id of this visitor's copy of the demo project, if they have one (matched by name)."""
    if not DEMO_FILE.exists():
        return None
    names = json.loads(DEMO_FILE.read_text(encoding="utf-8"))["project"]["name"]
    names = set(names.values()) if isinstance(names, dict) else {names}
    return next((p["id"] for p in projects_for(owner_id, session_id) if p["name"] in names), None)


def load_demo(owner_id: int | None, session_id: str | None, lang: str = settings.DEFAULT_LANGUAGE) -> int:
    """Copy the demo snapshot (samples/demo_project.json) into app.db for this visitor, at no cost.

    Texts are taken in `lang`. Section ids are matched to the current library by title (the
    library may have been rebuilt since the snapshot); sections no longer found are dropped.
    Returns the project id (the existing copy if the visitor already has one).
    """
    existing = demo_project_for(owner_id, session_id)
    if existing:
        return existing
    snap = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
    p = snap["project"]
    project_id = create_project(owner_id, session_id, _pick(p["name"], lang), _pick(p["brief"], lang), p["jurisdiction"])
    now = _now()
    with db.app() as con:
        for f in p.get("files", []):
            con.execute("INSERT INTO project_files (project_id, file_name, text, added_at) VALUES (?,?,?,?)",
                        (project_id, f["file_name"], f["text"], now))
        for f in snap["facts"]:
            con.execute("UPDATE facts SET value=?, source=?, quote=?, confirmed=? WHERE project_id=? AND key=?",
                        (_pick(f["value"], lang), f["source"], f["quote"], f["confirmed"], project_id, f["key"]))
        con.executemany("INSERT INTO gaps (project_id, topic, regulation) VALUES (?,?,?)",
                        [(project_id, _pick(g["topic"], lang), g["regulation"]) for g in snap["gaps"]])
    for d in snap["decisions"]:
        if library.document(d["document_id"]) is None:
            continue
        nodes = library.outline(d["document_id"], settings.TRIAGE_OUTLINE_DEPTH)
        by_id = {n["id"]: n for n in nodes}
        by_title = {(n["title"], n["page_start"]): n["id"] for n in nodes}
        sections = []
        for s in d["sections"]:
            same = by_id.get(s["id"])
            node_id = s["id"] if same and same["title"] == s["title"] else by_title.get((s["title"], s["page_start"]))
            if node_id is not None:
                sections.append(node_id)
        save_decision(project_id, d["document_id"], {"verdict": d["verdict"], "reason": _pick(d["reason"], lang),
                                                     "quote": d["quote"], "facts_used": d["facts_used"],
                                                     "sections": sections}, None)
    _load_demo_reviews(project_id, snap.get("reviews", []), lang)
    _load_demo_checks(project_id, snap.get("checks", []), lang)
    return project_id


def _demo_sections(project_id: int) -> Callable[[str], dict[str, int]]:
    """For the demo loaders: document_id → {section title: node id} of its reading list ({} when
    the document is not in the dossier), each document's outline read once."""
    decided, cache = decisions(project_id), {}

    def titles(document_id: str) -> dict[str, int]:
        if document_id not in cache:
            listed = set((decided.get(document_id) or {}).get("sections", []))
            cache[document_id] = {n["title"]: n["id"] for n in library.outline(document_id, settings.TRIAGE_OUTLINE_DEPTH)
                                  if n["id"] in listed} if document_id in decided else {}
        return cache[document_id]
    return titles


def _load_demo_checks(project_id: int, items: list[dict], lang: str) -> None:
    """The demo's stored compliance checks (sections found by title), in `lang` when available."""
    _, source_hash = check_source(project_id)
    titles = _demo_sections(project_id)
    for item in items:
        node_id = titles(item["document_id"]).get(item["section"])
        result = item["result"].get(lang) or item["result"].get(settings.DEFAULT_LANGUAGE)
        if node_id is not None and result:
            save_check(project_id, item["document_id"], node_id, result, source_hash, None)


def _load_demo_reviews(project_id: int, items: list[dict], lang: str) -> None:
    """The demo's example review: sections found by title (skipped when the library changed)."""
    titles = _demo_sections(project_id)
    for item in items:
        node_id = titles(item["document_id"]).get(item["section"]) if item.get("section") else 0
        if node_id is None:
            continue
        try:
            set_review(project_id, item["document_id"], node_id, item["status"], _pick(item.get("note", ""), lang))
        except ValueError:  # e.g. the document left the dossier
            continue
