"""Ingest: PDF → document, tree of nodes and passages in library.db (PyMuPDF, no model).

How a PDF is read
-----------------
1. **Rows.** Every page's text lines are grouped into rows (lines on the same baseline, in the
   same column), each with its font size, boldness and position. Two-column text is read left
   column first (`_reading_order`). Running headers and footers (rows in the top or
   bottom band that repeat on many pages, and bare page numbers) are dropped.
2. **Tree.** From the PDF bookmarks when they describe the document (`structure =
   "bookmarks"`; leftovers such as "portada.pdf" or "P" do not count); each bookmark is placed
   at the row of its page that carries its title. Otherwise from the
   headings found in the layout (`structure = "headings"`): bold rows larger than the body text
   (level = font size), and bold body-size rows that start like a heading ("Títol", "Capítol",
   "Sección", "Article 12", "Art. 12.-", "1.2.3 …"; level = that pattern). The four highest
   levels are kept, which gives a useful outline of depth 2–4. Table-of-contents pages are
   skipped, and a heading level seen on one page only (a cover) is ignored.
3. **Kind.** The commented editions of the CTE ("Documento Básico … con comentarios") print
   the binding text at the body size (10 pt), tables at 9 pt and the ministry's commentary at
   8 pt. In a commented document (its first pages say "con comentarios"), a row 1.5 to 2.5 pt
   smaller than the body size is "commentary"; everything else is "binding". The body size is
   the largest font size holding at least 15 % of the characters (commentary can outweigh the
   binding text in some Dcc documents). Smaller text (6–7 pt tables) stays binding.
4. **Passages.** The rows under each node are cut into passages of about
   `settings.PASSAGE_SIZE` characters with `settings.PASSAGE_OVERLAP`. A passage never spans
   two nodes, two pages or two kinds, so its page is exact and it can be highlighted.
   `section` is the path of node titles ("SI 3 › 4 Dimensionado …").

`sync()` keeps library.db in step with the folder library/: corpora from corpora.toml,
documents parsed only when their sha256 changed (or with rebuild=True), documents whose file
is gone removed. Embeddings are kept for passages whose text did not change, so re-parsing
costs nothing. Embedding is a separate, paid step (`embed_missing`), always shown with its
estimated cost first (`embedding_estimate`).
"""

from __future__ import annotations

import hashlib
import re
import threading
import tomllib
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pymupdf

from rulebook import costs, db, llm, settings

Progress = Callable[[int, int, str], None]  # (done, total, text)

BINDING, COMMENTARY = "binding", "commentary"
SEPARATOR = " › "  # Between node titles in a passage's section.
MAX_LEVELS = 4  # Heading levels kept when the tree comes from the layout.
BAND = 0.08  # Top and bottom share of a page where running headers and footers live.
COMMENTED = re.compile(r"con\s+comentarios", re.IGNORECASE)
LEADER = re.compile(r"(\.\s?){4,}|…{2,}")  # Dot leaders of a table of contents.
CONTENTS = re.compile(r"^(índice|indice|index|índex|sumari|sumario|contents|inhalt|inhaltsverzeichnis)$", re.I)

# Heading patterns of body-size bold rows → level (smaller = higher). Numbered headings
# ("1.2.3 Title") get 4 + the number of their parts.
_PATTERNS = [
    (re.compile(r"^(t[íi]tol|t[íi]tulo|title|part[e]?|libro|llibre)\b", re.I), 1),
    (re.compile(r"^(anejo|annex|anexo|ap[èé]ndix|ap[ée]ndice)\b", re.I), 1),
    (re.compile(r"^(cap[íi]tol|cap[íi]tulo|chapter)\b", re.I), 2),
    (re.compile(r"^(secci[óo]n?|section|subsecci[óo]n?)\b", re.I), 3),
    (re.compile(r"^(art[íi]culo|article|art\.)\s*\d", re.I), 4),
    (re.compile(r"^(disposici[óo]n?)\b", re.I), 2),
]
_NUMBERED = re.compile(r"^((?:[A-Z]\.)?\d{1,2}(?:\.\d{1,2}){0,4})\.?\s+\S")  # "1.2", "C.1"


@dataclass
class Row:
    """One line of text on a page (lines on the same baseline merged)."""

    page: int  # 1-based
    y: float  # top, in points
    bottom: float
    size: float
    bold: bool
    text: str
    kind: str = BINDING
    order: int = 0  # position in reading order (set by parse)


@dataclass
class NodeSpec:
    depth: int
    title: str
    page_start: int
    y: float  # where the node starts on page_start
    order: int = 0  # reading-order position of its first row: the rows from here on are its text
    parent: int | None = None  # index in Parsed.nodes
    page_end: int = 0


@dataclass
class PassageSpec:
    node: int | None  # index in Parsed.nodes
    page: int
    kind: str
    text: str
    section: str


@dataclass
class Parsed:
    pages: int
    words: int
    structure: str
    nodes: list[NodeSpec] = field(default_factory=list)
    passages: list[PassageSpec] = field(default_factory=list)


# --------------------------------------------------------------------------- reading a PDF

def _clean(text: str) -> str:
    text = text.replace("\u00ad", "").replace("\ufb01", "fi").replace("\ufb02", "fl")
    return re.sub(r"\s+", " ", text).strip()


def _rows(doc: pymupdf.Document) -> tuple[list[Row], list[float]]:
    """All rows of the document in reading order, and the height of each page."""
    rows, heights = [], []
    for page in doc:
        heights.append(page.rect.height)
        lines = []
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES)["blocks"]:
            for line in block.get("lines", []):
                spans = [s for s in line["spans"] if s["text"].strip()]
                if spans:
                    lines.append((line["bbox"], spans))
        groups: list[list] = []
        last_column = None
        for column, bbox, spans in _reading_order(lines, page.rect.width):
            if groups and column == last_column and abs(groups[-1][0][0][1] - bbox[1]) < 2.5:
                groups[-1].append((bbox, spans))
            else:
                groups.append([(bbox, spans)])
            last_column = column
        for group in groups:
            group.sort(key=lambda item: item[0][0])
            spans = [s for _, ss in group for s in ss]
            main = max(spans, key=lambda s: len(s["text"].strip()))
            text = _clean(" ".join(s["text"] for s in spans))
            if not text:
                continue
            bold = bool(main["flags"] & 16) or "bold" in main["font"].lower() or "black" in main["font"].lower()
            rows.append(Row(page.number + 1, min(b[1] for b, _ in group), max(b[3] for b, _ in group),
                            round(main["size"], 1), bold, text))
    return rows, heights


def _reading_order(lines: list, width: float) -> list[tuple[int, tuple, list]]:
    """A page's lines in reading order, as (column, bbox, spans); column 0 left / whole, 1 right.

    Top to bottom, except a stretch of two-column text (between lines that cross the middle of
    the page), which is read left column first, then right. A stretch only counts as two
    columns when both sides hold 5+ lines of a typical width of at least a quarter of the page:
    a table with narrow cells keeps its rows together.
    """
    middle, margin = width / 2, 0.02 * width
    lines = sorted(lines, key=lambda item: (item[0][1], item[0][0]))

    def side(bbox) -> int | None:
        if bbox[2] <= middle + margin:
            return 0
        return 1 if bbox[0] >= middle - margin else None

    def wide(column: list) -> bool:
        widths = sorted(b[2] - b[0] for b, _ in column)
        return widths[len(widths) // 2] >= 0.25 * width

    ordered: list[tuple[int, tuple, list]] = []
    stretch: list = []

    def flush() -> None:
        left = [line for line in stretch if side(line[0]) == 0]
        right = [line for line in stretch if side(line[0]) == 1]
        if len(left) >= 5 and len(right) >= 5 and wide(left) and wide(right):
            ordered.extend((0, b, s) for b, s in left)
            ordered.extend((1, b, s) for b, s in right)
        else:
            ordered.extend((0, b, s) for b, s in stretch)
        stretch.clear()

    for bbox, spans in lines:
        if side(bbox) is None:  # crosses the middle: ends a stretch of columns
            flush()
            ordered.append((0, bbox, spans))
        else:
            stretch.append((bbox, spans))
    flush()
    return ordered


def _drop_running_rows(rows: list[Row], heights: list[float]) -> list[Row]:
    """Remove running headers, footers and page numbers."""
    pages = len(heights)

    def in_band(r: Row) -> bool:
        h = heights[r.page - 1]
        return r.y < h * BAND or r.bottom > h * (1 - BAND)

    def key(r: Row) -> str:
        return re.sub(r"\d+", "#", r.text.lower())

    counts = Counter()
    for page, texts in _by_page({(r.page, key(r)) for r in rows if in_band(r)}).items():
        counts.update(texts)
    repeated = {k for k, n in counts.items() if pages >= 4 and n >= max(2, 0.3 * pages)}
    return [r for r in rows if not (in_band(r) and (key(r) in repeated or re.fullmatch(r"[-–\s\d/|.]*|p[àa]g(ina)?\.? ?\d+.*", r.text, re.I)))]


def _by_page(pairs: set[tuple[int, str]]) -> dict[int, set[str]]:
    result: dict[int, set[str]] = {}
    for page, text in pairs:
        result.setdefault(page, set()).add(text)
    return result


def _body_size(rows: list[Row]) -> float:
    """The largest font size holding at least 15 % of the characters (see module docstring)."""
    chars = Counter()
    for r in rows:
        chars[round(r.size)] += len(r.text)
    total = sum(chars.values()) or 1
    big = [size for size, n in chars.items() if n >= 0.15 * total]
    return float(max(big) if big else (chars.most_common(1)[0][0] if chars else 10))


def _mark_commentary(rows: list[Row], body: float, commented: bool) -> None:
    if not commented:
        return
    for r in rows:
        if body - 2.6 <= r.size <= body - 1.4:
            r.kind = COMMENTARY


# --------------------------------------------------------------------------- the tree

def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def _useful_bookmarks(toc: list, pages: int) -> bool:
    """True if the bookmarks describe the document. Some PDFs carry leftovers of how they were
    assembled ("portada.pdf", "P", "R"): with fewer than max(3, pages / 20) real titles (four
    letters or more, not a file name), the headings of the layout give the better tree."""
    titles = {_norm(entry[1]) for entry in toc
              if len(re.findall(r"[^\W\d_]", entry[1])) >= 4 and not re.search(r"\.pdf\s*$", entry[1], re.I)}
    return len(titles) >= max(3, pages // 20)


def _tree_from_bookmarks(toc: list, rows: list[Row]) -> list[NodeSpec]:
    by_page: dict[int, list[tuple[str, Row]]] = {}
    for r in rows:
        by_page.setdefault(r.page, []).append((_norm(r.text), r))
    nodes = []
    for entry in toc:
        level, title, page = entry[0], _clean(entry[1]), entry[2]
        if page < 1 or not title:
            continue
        y, wanted = 0.0, _norm(title)
        # Not found on its page: the node starts with the page's first row.
        order = next((r.order for r in rows if r.page >= page), len(rows))
        for have, r in by_page.get(page, []):
            if len(have) >= 4 and (have.startswith(wanted[:30]) or wanted.startswith(have)):
                y, order = max(r.y - 1, 0.0), r.order
                break
        nodes.append(NodeSpec(level, title, page, y, order))
    return nodes


def _pattern_level(text: str) -> int | None:
    for pattern, level in _PATTERNS:
        if pattern.match(text):
            return level
    m = _NUMBERED.match(text)
    if m and re.search(r"[A-Za-zÀ-ÿ]{3}", text):
        return 4 + len(m.group(1).split("."))
    return None


def _tree_from_headings(rows: list[Row], body: float, pages: int) -> list[NodeSpec]:
    toc_pages = {p for p, n in Counter(r.page for r in rows if LEADER.search(r.text)).items() if n >= 4}
    toc_pages |= {r.page for r in rows if CONTENTS.match(r.text)}
    candidates: list[tuple[tuple, Row]] = []  # (level key, row)
    for r in rows:
        if r.page in toc_pages or r.kind == COMMENTARY or len(r.text) > 150 or LEADER.search(r.text):
            continue
        if (r.page == 1 and pages >= 10) or not re.search(r"[A-Za-zÀ-ÿ]{2}", r.text):
            continue  # the cover of a long document, or a formula
        if r.size >= body + 0.9 and (r.bold or r.size >= body + 3):
            # Level by size; within one size, "1.2.3" is below "1.2", which is below "1".
            numbered = _NUMBERED.match(r.text)
            key = (-round(r.size * 2) / 2, len(numbered.group(1).split(".")) - 1 if numbered else 0)
        elif r.bold and abs(r.size - body) < 0.9 and (level := _pattern_level(r.text)) is not None:
            key = (-body, level)
        else:
            continue
        candidates.append((key, r))
    # A table of contents without dot leaders: a page holding 3+ headings that come again later.
    seen_later: Counter = Counter()
    last_page: dict[str, int] = {}
    for _, r in candidates:
        last_page[_norm(r.text)] = r.page
    for _, r in candidates:
        if last_page[_norm(r.text)] > r.page:
            seen_later[r.page] += 1
    candidates = [(k, r) for k, r in candidates if seen_later[r.page] < 3]
    # A level seen on one page only is a cover or a title page, not a heading level.
    pages_of: dict[tuple, set[int]] = {}
    for key, r in candidates:
        pages_of.setdefault(key, set()).add(r.page)
    keys = sorted(k for k, ps in pages_of.items() if len(ps) >= 2 or pages < 10)[:MAX_LEVELS]
    level_of = {k: i + 1 for i, k in enumerate(keys)}
    nodes: list[NodeSpec] = []
    previous: Row | None = None
    for key, r in candidates:
        node = nodes[-1] if nodes else None
        # A heading written over two lines: same size, same page, right below, no new number.
        if (previous and node and previous.size == r.size and node.page_start == r.page
                and 0 <= r.y - previous.bottom < 1.2 * r.size and _pattern_level(r.text) is None):
            node.title = node.title[:-1] + r.text if node.title.endswith("-") else f"{node.title} {r.text}"
            previous = r
        elif key in level_of and re.search(r"[A-Za-zÀ-ÿ]{4}", r.text):
            nodes.append(NodeSpec(level_of[key], r.text, r.page, max(r.y - 1, 0.0), r.order))
            previous = r
        else:
            previous = None
    return nodes


def _link_tree(nodes: list[NodeSpec], heights: list[float]) -> None:
    """Set depth (1 = top, no gaps), parent and page_end of nodes in pre-order."""
    stack: list[tuple[int, int]] = []  # (level, index)
    levels = [n.depth for n in nodes]
    for i, n in enumerate(nodes):
        while stack and stack[-1][0] >= levels[i]:
            stack.pop()
        n.parent = stack[-1][1] if stack else None
        n.depth = nodes[n.parent].depth + 1 if n.parent is not None else 1
        stack.append((levels[i], i))
    last = len(heights)
    for i, n in enumerate(nodes):
        end = last
        for later in nodes[i + 1:]:
            if later.depth <= n.depth:
                end = later.page_start if later.y > 0.15 * heights[later.page_start - 1] else later.page_start - 1
                break
        n.page_end = max(n.page_start, min(end, last))


def _section_paths(nodes: list[NodeSpec]) -> list[str]:
    paths = []
    for n in nodes:
        paths.append(n.title if n.parent is None else paths[n.parent] + SEPARATOR + n.title)
    return paths


# --------------------------------------------------------------------------- passages

def split(text: str, size: int = settings.PASSAGE_SIZE, overlap: int = settings.PASSAGE_OVERLAP) -> list[str]:
    """Cut a text into pieces of about `size` characters that overlap by about `overlap`.

    Cuts fall after a sentence or line end when there is one in the last 40 % of a piece,
    else at a space.
    """
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    pieces, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            window = text[start + int(size * 0.6):end]
            cut = max(window.rfind(". "), window.rfind("\n"), window.rfind("; "))
            if cut < 0:
                cut = window.rfind(" ")
            if cut >= 0:
                end = start + int(size * 0.6) + cut + 1
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        next_start = max(end - overlap, start + 1)
        space = text.find(" ", next_start)
        start = space + 1 if 0 <= space < end else next_start
    return [p for p in pieces if p]


def _passages(rows: list[Row], nodes: list[NodeSpec]) -> list[PassageSpec]:
    """Group rows by (node, page, kind) runs and cut each run into passages."""
    starts = sorted(range(len(nodes)), key=lambda i: (nodes[i].order, i))
    paths = _section_paths(nodes)
    result: list[PassageSpec] = []
    run: list[Row] = []
    run_node: int | None = None
    pointer = -1

    def flush() -> None:
        if not run:
            return
        parts = [run[0].text]
        for before, row in zip(run, run[1:]):
            gap = row.y - before.bottom
            if parts[-1].endswith("-") and not parts[-1].endswith(" -") and row.text[:1].islower():
                parts[-1] = parts[-1][:-1] + row.text  # a word cut at the end of the line
            elif gap > 0.6 * row.size or gap < -row.size:
                parts.append("\n" + row.text)  # a new paragraph, or the top of the next column
            else:
                parts.append(" " + row.text)
        section = paths[run_node] if run_node is not None else ""
        for piece in split("".join(parts)):
            if len(piece) >= 3:
                result.append(PassageSpec(run_node, run[0].page, run[0].kind, piece, section))
        run.clear()

    for r in rows:
        while pointer + 1 < len(starts) and nodes[starts[pointer + 1]].order <= r.order:
            pointer += 1
        node = starts[pointer] if pointer >= 0 else None
        if run and (node != run_node or r.page != run[-1].page or r.kind != run[-1].kind):
            flush()
        run_node = node
        run.append(r)
    flush()
    return result


def parse(path: Path) -> Parsed:
    """Read one PDF into its tree and passages (no database)."""
    with pymupdf.open(path) as doc:
        rows, heights = _rows(doc)
        toc = doc.get_toc()
    rows = _drop_running_rows(rows, heights)
    for order, r in enumerate(rows):
        r.order = order
    body = _body_size(rows)
    first_pages = " ".join(r.text for r in rows if r.page <= 3)
    _mark_commentary(rows, body, bool(COMMENTED.search(first_pages)))
    if _useful_bookmarks(toc, len(heights)):
        structure, nodes = "bookmarks", _tree_from_bookmarks(toc, rows)
    else:
        structure, nodes = "headings", _tree_from_headings(rows, body, len(heights))
    if not nodes:
        structure = "none"
    _link_tree(nodes, heights)
    words = sum(len(r.text.split()) for r in rows)
    return Parsed(len(heights), words, structure, nodes, _passages(rows, nodes))


# --------------------------------------------------------------------------- the database

_write_lock = threading.Lock()  # One writer at a time (upload runs, CLI).


def load_corpora() -> list[dict]:
    """The [[corpus]] entries of corpora.toml, in file order."""
    with open(settings.CORPORA_FILE, "rb") as f:
        return tomllib.load(f).get("corpus", [])


def _save_corpora(con) -> set[str]:
    import json

    ids = set()
    for position, c in enumerate(load_corpora()):
        ids.add(c["id"])
        con.execute(
            "INSERT INTO corpora (id, name, names, description, descriptions, jurisdiction, domain, position)"
            " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, names=excluded.names,"
            " description=excluded.description, descriptions=excluded.descriptions,"
            " jurisdiction=excluded.jurisdiction, domain=excluded.domain, position=excluded.position",
            (c["id"], c.get("name", c["id"]), json.dumps(c.get("names", {}), ensure_ascii=False),
             c.get("description", ""), json.dumps(c.get("descriptions", {}), ensure_ascii=False),
             c.get("jurisdiction", ""), c.get("domain", "building"), position),
        )
    return ids


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _search_text(file_name: str, section: str, text: str) -> str:
    return f"{Path(file_name).stem}\n{section}\n{text}"


def _delete(con, document_id: str) -> dict[str, bytes]:
    """Delete a document from the database; return its embeddings by passage text."""
    kept = {}
    for row in con.execute("SELECT id, text, embedding FROM passages WHERE document_id=?", (document_id,)).fetchall():
        con.execute("DELETE FROM passages_fts WHERE rowid=?", (row["id"],))
        if row["embedding"] is not None:
            kept[row["text"]] = row["embedding"]
    con.execute("DELETE FROM passages WHERE document_id=?", (document_id,))
    con.execute("DELETE FROM nodes WHERE document_id=?", (document_id,))
    con.execute("DELETE FROM documents WHERE id=?", (document_id,))
    return kept


def store(corpus_id: str, path: Path, parsed: Parsed | None = None, sha: str | None = None) -> str:
    """Parse (unless given) and write one document, replacing an older version. Returns its id."""
    parsed = parsed or parse(path)
    document_id = f"{corpus_id}/{path.name}"
    with _write_lock, db.library() as con:
        kept = _delete(con, document_id)
        con.execute(
            "INSERT INTO documents (id, corpus_id, file_name, title, pages, words, sha256, structure, added_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (document_id, corpus_id, path.name, path.stem, parsed.pages, parsed.words, sha or _sha256(path),
             parsed.structure, datetime.now(timezone.utc).isoformat()),
        )
        ids: list[int] = []
        for position, n in enumerate(parsed.nodes):
            cur = con.execute(
                "INSERT INTO nodes (document_id, parent_id, position, depth, title, page_start, page_end)"
                " VALUES (?,?,?,?,?,?,?)",
                (document_id, ids[n.parent] if n.parent is not None else None, position, n.depth, n.title,
                 n.page_start, n.page_end),
            )
            ids.append(int(cur.lastrowid))
        for p in parsed.passages:
            cur = con.execute(
                "INSERT INTO passages (document_id, node_id, page, kind, text, section, embedding) VALUES (?,?,?,?,?,?,?)",
                (document_id, ids[p.node] if p.node is not None else None, p.page, p.kind, p.text, p.section,
                 kept.get(p.text)),
            )
            con.execute("INSERT INTO passages_fts (rowid, search_text) VALUES (?,?)",
                        (cur.lastrowid, _search_text(path.name, p.section, p.text)))
    return document_id


def remove(document_id: str, delete_file: bool = True) -> None:
    """Remove a document from the library (and its file from library/)."""
    with _write_lock, db.library() as con:
        _delete(con, document_id)
    if delete_file:
        from rulebook import library

        file = library.file_path(document_id)
        if file.exists():
            file.unlink()


def library_files() -> list[tuple[str, Path]]:
    """(corpus id, file) of every PDF in library/<corpus id>/ for the corpora of corpora.toml."""
    found = []
    for c in load_corpora():
        folder = settings.LIBRARY_DIR / c["id"]
        if folder.is_dir():
            found += [(c["id"], f) for f in sorted(folder.iterdir()) if f.suffix.lower() == ".pdf"]
    return found


def sync(rebuild: bool = False, progress: Progress | None = None) -> dict:
    """Bring library.db in step with library/. Returns counts {parsed, unchanged, removed}."""
    with _write_lock, db.library() as con:
        _save_corpora(con)
        known = {r["id"]: r["sha256"] for r in con.execute("SELECT id, sha256 FROM documents")}
    files = library_files()
    present = {f"{c}/{f.name}" for c, f in files}
    removed = 0
    for document_id in set(known) - present:
        remove(document_id, delete_file=False)
        removed += 1
    parsed = unchanged = 0
    failed: list[str] = []  # files that could not be read: skipped, so one bad file blocks nothing
    empty: list[str] = []   # files without a text layer (scans): stored, but nothing to search
    for i, (corpus_id, file) in enumerate(files):
        document_id = f"{corpus_id}/{file.name}"
        sha = _sha256(file)
        if not rebuild and known.get(document_id) == sha:
            unchanged += 1
            continue
        if progress:
            progress(i, len(files), file.name)
        try:
            store(corpus_id, file, sha=sha)
        except Exception as error:  # noqa: BLE001 — reported to the admin, the rest goes on
            print(f"Could not parse {document_id}: {error}")
            failed.append(document_id)
            continue
        parsed += 1
        with db.library() as con:
            if not con.execute("SELECT 1 FROM passages WHERE document_id=? LIMIT 1", (document_id,)).fetchone():
                empty.append(document_id)
    if progress:
        progress(len(files), len(files), "")
    _forget_caches()
    return {"parsed": parsed, "unchanged": unchanged, "removed": removed, "failed": failed, "empty": empty}


def compact() -> None:
    """Merge the keyword index, reclaim free space and fold the WAL into library.db, so the
    committed file is complete on its own (run by build_library after a change)."""
    with _write_lock:
        with db.library() as con:
            con.execute("INSERT INTO passages_fts(passages_fts) VALUES('optimize')")
        with db.library() as con:
            con.execute("VACUUM")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _forget_caches() -> None:
    from rulebook import library

    library.forget_caches()


# --------------------------------------------------------------------------- embeddings (paid)

def embedding_text(section: str, text: str) -> str:
    return f"{section}\n{text}" if section else text


def embedding_estimate() -> dict:
    """Passages without an embedding, their characters, estimated tokens (chars/4) and cost."""
    with db.library() as con:
        row = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(text) + LENGTH(section) + 1), 0) FROM passages WHERE embedding IS NULL"
        ).fetchone()
    tokens = int(row[1]) // 4
    return {"passages": int(row[0]), "chars": int(row[1]), "tokens": tokens,
            "cost": tokens * settings.EMBEDDING_PRICE_PER_MILLION_TOKENS / 1_000_000,
            "model": settings.EMBEDDING_MODEL}


def embed_missing(progress: Progress | None = None, run_id: str | None = None, batch: int = 500,
                  should_stop: Callable[[], bool] | None = None) -> dict:
    """Embed every passage that has no embedding (paid; ledger account "library")."""
    with db.library() as con:
        todo = con.execute("SELECT id, section, text FROM passages WHERE embedding IS NULL ORDER BY id").fetchall()
    done, cost = 0, 0.0
    for start in range(0, len(todo), batch):
        if should_stop and should_stop():
            break
        rows = todo[start:start + batch]
        embedded = llm.get().embed([embedding_text(r["section"], r["text"]) for r in rows])
        cost += costs.record(embedded.usage, account="library", run_id=run_id) or 0.0
        with _write_lock, db.library() as con:
            for r, vector in zip(rows, embedded.vectors):
                con.execute("UPDATE passages SET embedding=? WHERE id=?",
                            (np.asarray(vector, dtype=np.float16).tobytes(), r["id"]))
        done += len(rows)
        if progress:
            progress(done, len(todo), "")
    _forget_caches()
    return {"embedded": done, "cost": cost}
