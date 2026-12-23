"""The library: corpora, documents, their outlines and passages, search and page images.

Read-only access to library.db (written by ingest.py); the contract is in docs/contracts.md.

Search
------
- Keyword: SQLite FTS5 with bm25 over file name + section + text. The query is made safe for
  FTS5 (only word characters survive), stopwords of Spanish, Catalan, English and German are
  dropped, and the remaining terms are ORed, with prefix matching for terms of 4+ letters
  ("escalera" also finds "escaleras"). Accents are ignored (tokenizer remove_diacritics).
- Vector: cosine similarity with numpy over the float16 embeddings, held in memory and
  reloaded when the set of embedded passages changes. Used only when hybrid=True and the
  filtered passages have embeddings; otherwise the search is keyword-only and every Hit has
  vector_rank None. The query embedding is a paid request: its Usage is returned and the
  caller records it.
- Both sides fetch `settings.CANDIDATES_PER_SEARCH` candidates after filtering by corpus and
  document, and are merged by Reciprocal Rank Fusion: score = Σ 1 / (RRF_CONSTANT + rank).

Page images are rendered with PyMuPDF at about 110 dpi; the passage is highlighted by
searching its words on the page (`page.search_for`) in pieces of a few words, so a passage
that wraps over many lines is highlighted whole. Renders are cached in memory (LRU).
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pymupdf

from rulebook import db, llm, settings
from rulebook.llm import Usage

DPI = 110
COMMENTARY_PREFIX = "[commentary] "
SCOPE_TITLES = re.compile(
    r"[áa]mbito\s+de\s+aplicaci|[àa]mbit\s+(d.aplicaci|territorial)|\bscope\b|geltungsbereich|anwendungsbereich", re.I)
LEADER = re.compile(r"(\.\s?){6,}")  # dot leaders of a table of contents
OBJECT_TITLES = re.compile(r"^\W*([ivx\d.]+\s+)?(objeto|objecte|object|purpose)\b", re.I)


@dataclass
class Corpus:
    id: str
    name: str
    names: dict = field(default_factory=dict)
    description: str = ""
    descriptions: dict = field(default_factory=dict)
    jurisdiction: str = ""
    domain: str = "building"
    position: int = 0

    def label(self, lang: str) -> str:
        return self.names.get(lang) or self.name

    def text(self, lang: str) -> str:
        return self.descriptions.get(lang) or self.description


@dataclass
class Hit:
    passage_id: int
    document_id: str
    corpus_id: str
    file_name: str
    title: str
    section: str
    page: int
    kind: str
    text: str
    score: float
    keyword_rank: int | None = None
    vector_rank: int | None = None
    keyword_score: float | None = None
    similarity: float | None = None


# --------------------------------------------------------------------------- corpora, documents

def corpora() -> list[Corpus]:
    """The corpora, in corpora.toml order (as written to library.db by the last build)."""
    with db.library() as con:
        rows = con.execute("SELECT * FROM corpora ORDER BY position, id").fetchall()
    return [Corpus(r["id"], r["name"], json.loads(r["names"]), r["description"], json.loads(r["descriptions"]),
                   r["jurisdiction"], r["domain"], r["position"]) for r in rows]


def corpora_for(jurisdiction: str, domain: str = "building") -> list[Corpus]:
    """Corpora of the domain whose jurisdiction is on the path: "es/ct/x" → es, es/ct, es/ct/x."""
    parts = [p for p in jurisdiction.strip("/").split("/") if p]
    prefixes = {"/".join(parts[:i]) for i in range(1, len(parts) + 1)}
    return [c for c in corpora() if c.domain == domain and c.jurisdiction in prefixes]


_DOCUMENT_SQL = """
SELECT d.id, d.corpus_id, d.file_name, d.title, d.pages, d.words, d.structure, d.added_at,
       (SELECT COUNT(*) FROM nodes n WHERE n.document_id = d.id) AS nodes,
       (SELECT COUNT(*) FROM passages p WHERE p.document_id = d.id) AS passages,
       (SELECT COUNT(*) FROM passages p WHERE p.document_id = d.id AND p.kind = 'commentary') AS commentary_passages,
       (SELECT COUNT(*) FROM passages p WHERE p.document_id = d.id AND p.embedding IS NOT NULL) AS embedded_passages
FROM documents d LEFT JOIN corpora c ON c.id = d.corpus_id
"""


def documents(corpus_ids: list[str] | None = None) -> list[dict]:
    """Documents (of the given corpora), by corpus order then title, with their counts."""
    sql, params = _DOCUMENT_SQL, []
    if corpus_ids is not None:
        sql += f" WHERE d.corpus_id IN ({','.join('?' * len(corpus_ids))})"
        params = list(corpus_ids)
    with db.library() as con:
        rows = con.execute(sql + " ORDER BY c.position, d.title", params).fetchall()
    return [dict(r) for r in rows]


def document(document_id: str) -> dict | None:
    with db.library() as con:
        row = con.execute(_DOCUMENT_SQL + " WHERE d.id = ?", (document_id,)).fetchone()
    return dict(row) if row else None


def outline(document_id: str, max_depth: int = 2) -> list[dict]:
    """The document's tree down to max_depth, in pre-order."""
    with db.library() as con:
        rows = con.execute(
            "SELECT id, parent_id, depth, title, page_start, page_end FROM nodes"
            " WHERE document_id=? AND depth<=? ORDER BY position", (document_id, max_depth)).fetchall()
    return [dict(r) for r in rows]


def existing_nodes(node_ids: list[int]) -> set[int]:
    """Those of the node ids still in the library (ids are never reused, so a rebuild drops some)."""
    found: set[int] = set()
    with db.library() as con:
        for start in range(0, len(node_ids), 500):  # SQLite caps the number of parameters
            chunk = node_ids[start:start + 500]
            found.update(r[0] for r in con.execute(f"SELECT id FROM nodes WHERE id IN ({','.join('?' * len(chunk))})",
                                                    chunk))
    return found


def node(node_id: int) -> dict | None:
    """A node with its document_id and path (titles from the root to the node)."""
    with db.library() as con:
        row = con.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
        if not row:
            return None
        result, path, parent = dict(row), [row["title"]], row["parent_id"]
        while parent is not None:
            up = con.execute("SELECT title, parent_id FROM nodes WHERE id=?", (parent,)).fetchone()
            if not up:
                break
            path.insert(0, up["title"])
            parent = up["parent_id"]
    result["path"] = path
    return result


def _subtree_ids(con, n: dict) -> list[int]:
    """Ids of a node and all nodes below it (pre-order positions up to the next sibling)."""
    rows = con.execute("SELECT id, depth FROM nodes WHERE document_id=? AND position>=? ORDER BY position",
                       (n["document_id"], n["position"])).fetchall()
    ids = [rows[0]["id"]]
    for r in rows[1:]:
        if r["depth"] <= n["depth"]:
            break
        ids.append(r["id"])
    return ids


def _overlap(before: str, after: str) -> int:
    """Length of the end of `before` repeated at the start of `after` (passage overlap)."""
    for k in range(min(len(before), len(after), settings.PASSAGE_OVERLAP + 60), 15, -1):
        if before.endswith(after[:k]):
            return k
    return 0


def _compose(rows, max_chars: int) -> tuple[str, list[int], bool]:
    """Text of passages in reading order: overlaps removed, "[p. N]" where a page starts,
    commentary prefixed. Returns (text, passage ids used, truncated)."""
    parts: list[str] = []
    ids: list[int] = []
    length, page, previous = 0, None, None
    for r in rows:
        text = r["text"]
        if previous is not None and (previous["node_id"], previous["page"], previous["kind"]) == (r["node_id"], r["page"], r["kind"]):
            text = text[_overlap(previous["text"], text):].lstrip()
            piece = " " + text if text else ""
        else:
            marker = f"[p. {r['page']}]\n" if r["page"] != page else ""
            piece = ("\n\n" if parts else "") + marker + (COMMENTARY_PREFIX if r["kind"] == "commentary" else "") + text
        if length + len(piece) > max_chars:
            if not parts:
                parts.append(piece[:max_chars])
                ids.append(r["id"])
            return "".join(parts), ids, True
        parts.append(piece)
        ids.append(r["id"])
        length += len(piece)
        page, previous = r["page"], r
    return "".join(parts), ids, False


def own_parts(document_id: str, listed: list[int]) -> dict[int, dict]:
    """For each listed node: the nodes whose text is its own (its subtree minus the subtrees of
    other listed nodes) and the length of that text. One pass over the document, no text read.
    Returns {node_id: {"nodes": [ids], "chars": n}}."""
    with db.library() as con:
        nodes = con.execute("SELECT id, depth FROM nodes WHERE document_id=? ORDER BY position", (document_id,)).fetchall()
        sizes = dict(con.execute("SELECT node_id, SUM(LENGTH(text)) FROM passages WHERE document_id=? GROUP BY node_id",
                                 (document_id,)).fetchall())
    wanted, result = set(listed), {}
    for i, n in enumerate(nodes):
        if n["id"] not in wanted:
            continue
        own, skip_depth = [n["id"]], None
        for m in nodes[i + 1:]:
            if m["depth"] <= n["depth"]:
                break
            if skip_depth is not None and m["depth"] > skip_depth:
                continue
            skip_depth = None
            if m["id"] in wanted:  # read on its own: leave its subtree out
                skip_depth = m["depth"]
                continue
            own.append(m["id"])
        result[n["id"]] = {"nodes": own, "chars": sum(sizes.get(x) or 0 for x in own)}
    return result


def nodes_text(node_ids: list[int], max_chars: int = settings.MAX_SECTION_CHARS) -> str:
    """The text of these nodes' own passages, composed like section_text."""
    if not node_ids:
        return ""
    with db.library() as con:
        rows = con.execute(f"SELECT id, node_id, page, kind, text FROM passages WHERE node_id IN ({','.join('?' * len(node_ids))})"
                           " ORDER BY id", node_ids).fetchall()
    return _compose(rows, max_chars)[0]


def section_text(node_id: int, max_chars: int = settings.MAX_SECTION_CHARS) -> dict:
    """The whole text of a node and the nodes below it, with "[p. N]" page markers and
    commentary paragraphs prefixed "[commentary] "."""
    n = node(node_id)
    if not n:
        return {"node": None, "text": "", "passage_ids": [], "truncated": False}
    with db.library() as con:
        ids = _subtree_ids(con, n)
        rows = con.execute(
            f"SELECT id, node_id, page, kind, text FROM passages WHERE node_id IN ({','.join('?' * len(ids))})"
            " ORDER BY id", ids).fetchall()
    text, used, truncated = _compose(rows, max_chars)
    return {"node": n, "text": text, "passage_ids": used, "truncated": truncated}


def scope_text(document_id: str, max_chars: int = 6000) -> str:
    """The document's own statement of scope, else the text of its first pages.

    Scope nodes are those titled "Ámbito de aplicación", "Àmbit d'aplicació", "Scope" … (all
    of them, e.g. one per section of a CTE Documento Básico); failing those, "Objeto" /
    "Objecte". Each is preceded by its path.
    """
    with db.library() as con:
        nodes = con.execute("SELECT id, title FROM nodes WHERE document_id=? ORDER BY position",
                            (document_id,)).fetchall()
    chosen = [r for r in nodes if SCOPE_TITLES.search(r["title"])] or [r for r in nodes if OBJECT_TITLES.search(r["title"])]
    parts, length = [], 0
    for r in chosen:
        if length >= max_chars - 200:
            break
        section = section_text(r["id"], max_chars - length)
        if section["text"]:
            piece = " › ".join(section["node"]["path"]) + "\n" + section["text"]
            parts.append(piece)
            length += len(piece) + 2
    if parts:
        return "\n\n".join(parts)[:max_chars]
    with db.library() as con:
        rows = con.execute("SELECT id, node_id, page, kind, text FROM passages WHERE document_id=? ORDER BY id LIMIT 80",
                           (document_id,)).fetchall()
    return _compose([r for r in rows if not LEADER.search(r["text"])], max_chars)[0]  # without contents pages


# --------------------------------------------------------------------------- search

STOPWORDS = set("""
a al algo algun alguna algunas alguno algunos ante antes aquel aquella aquellas aquellos aqui asi aun cada
como con contra cual cuales cuando de del desde donde dos el ella ellas ellos en entre era es esa esas ese
eso esos esta estan estas este esto estos fue ha hay la las le les lo los mas me mi muy no nos o os para
pero por porque que quien se ser sin sino sobre su sus tal tambien tan te tiene todo todos tu un una
uno unos y ya debe deben puede pueden segun cuanto
als amb aquest aquesta aquests aquestes cap d dels des els et fins i l li ls m ma mes meu n ni nosaltres
on per perque pot poden qual quan qui s sa seu seva ses son sota sou t tot tots va van vosaltres han hi ho cal
an and are as at be but by can do does for from has have how if in into is it its may must not of on or
should so such than that the their then there these they this to was what when where which who will with
would
aber alle am auf aus bei bin bis das dass dem den der des die doch du durch ein eine einem einen einer
eines er fur hat ich ihr im ist ja kann mit muss nach nicht noch nur oder sich sie sind uber um und uns
von vor war wenn wer wie wir wird zu zum zur
""".split())


def _fold(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", word.lower()) if not unicodedata.combining(c))


def fts_query(query: str) -> str:
    """A safe FTS5 query: terms ORed, stopwords dropped, prefix match for terms of 4+ letters."""
    terms: list[str] = []
    for word in re.findall(r"\w+", query, flags=re.UNICODE):
        folded = _fold(word).replace("_", "")
        if not folded or folded in STOPWORDS or (len(folded) < 2 and not folded.isdigit()):
            continue
        term = f'"{folded}"' + ("*" if len(folded) >= 4 and not folded.isdigit() else "")
        if term not in terms:
            terms.append(term)
    return " OR ".join(terms)


def _filter_sql(corpus_ids: list[str], document_ids: list[str] | None) -> tuple[str, list]:
    sql = f" AND d.corpus_id IN ({','.join('?' * len(corpus_ids))})"
    params = list(corpus_ids)
    if document_ids is not None:
        sql += f" AND p.document_id IN ({','.join('?' * len(document_ids))})"
        params += list(document_ids)
    return sql, params


def _keyword(query: str, corpus_ids: list[str], document_ids: list[str] | None, limit: int) -> list[tuple[int, float]]:
    match = fts_query(query)
    if not match:
        return []
    where, params = _filter_sql(corpus_ids, document_ids)
    with db.library() as con:
        rows = con.execute(
            "SELECT p.id AS id, bm25(passages_fts) AS rank FROM passages_fts"
            " JOIN passages p ON p.id = passages_fts.rowid JOIN documents d ON d.id = p.document_id"
            f" WHERE passages_fts MATCH ?{where} ORDER BY rank LIMIT ?", [match, *params, limit]).fetchall()
    return [(r["id"], -float(r["rank"])) for r in rows]


class _Vectors:
    """The normalised embedding matrix in memory, reloaded when the embedded set changes."""

    def __init__(self) -> None:
        self.key = None
        self.ids = np.zeros(0, dtype=np.int64)
        self.documents = np.zeros(0, dtype=object)
        self.matrix = np.zeros((0, 0), dtype=np.float16)
        self.lock = threading.Lock()

    def load(self) -> "_Vectors":
        with db.library() as con:
            key = (str(db.path("library")),) + tuple(con.execute(
                "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(id), 0) FROM passages WHERE embedding IS NOT NULL"
            ).fetchone())
        with self.lock:
            if key != self.key:
                with db.library() as con:
                    rows = con.execute("SELECT id, document_id, embedding FROM passages"
                                       " WHERE embedding IS NOT NULL ORDER BY id").fetchall()
                if rows:
                    matrix = np.stack([np.frombuffer(r["embedding"], dtype=np.float16) for r in rows]).astype(np.float32)
                    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-9
                    self.matrix = matrix.astype(np.float16)
                else:
                    self.matrix = np.zeros((0, 0), dtype=np.float16)
                self.ids = np.array([r["id"] for r in rows], dtype=np.int64)
                self.documents = np.array([r["document_id"] for r in rows], dtype=object)
                self.key = key
        return self


_vectors = _Vectors()


def _vector(query: str, corpus_ids: list[str], document_ids: list[str] | None, limit: int
            ) -> tuple[list[tuple[int, float]], list[Usage]]:
    """Vector candidates; ([], []) without a request when no allowed passage has embeddings."""
    vectors = _vectors.load()
    if not len(vectors.ids):
        return [], []
    with db.library() as con:  # ids only: documents() also counts every document's passages
        allowed = {r[0] for r in con.execute(
            f"SELECT id FROM documents WHERE corpus_id IN ({','.join('?' * len(corpus_ids))})", list(corpus_ids))}
    if document_ids is not None:
        allowed &= set(document_ids)
    mask = np.isin(vectors.documents, list(allowed))
    if not mask.any():
        return [], []
    embedded = llm.get().embed([query])
    q = np.asarray(embedded.vectors[0], dtype=np.float32)
    if q.shape[0] != vectors.matrix.shape[1]:
        return [], [embedded.usage]  # embedded with another model: the library must be re-embedded
    q /= np.linalg.norm(q) + 1e-9
    similarity = vectors.matrix[mask].astype(np.float32) @ q
    ids = vectors.ids[mask]
    order = np.argsort(-similarity)[:limit]
    return [(int(ids[i]), float(similarity[i])) for i in order], [embedded.usage]


_PASSAGE_SQL = ("SELECT p.id, p.document_id, d.corpus_id, d.file_name, d.title, p.section, p.page, p.kind, p.text,"
                " p.node_id FROM passages p JOIN documents d ON d.id = p.document_id")


def search(query: str, corpus_ids: list[str], hybrid: bool = True, k: int = settings.TOP_K,
           document_ids: list[str] | None = None) -> tuple[list[Hit], list[Usage]]:
    """Keyword (+ vector, if hybrid and embeddings exist) search merged by RRF."""
    if not corpus_ids or (document_ids is not None and not document_ids) or not query.strip():
        return [], []
    candidates = settings.CANDIDATES_PER_SEARCH
    keyword = _keyword(query, corpus_ids, document_ids, candidates)
    vector, usage = _vector(query, corpus_ids, document_ids, candidates) if hybrid else ([], [])
    merged: dict[int, dict] = {}
    for rank, (pid, score) in enumerate(keyword, 1):
        entry = merged.setdefault(pid, {"score": 0.0})
        entry.update(keyword_rank=rank, keyword_score=score)
        entry["score"] += 1 / (settings.RRF_CONSTANT + rank)
    for rank, (pid, similarity) in enumerate(vector, 1):
        entry = merged.setdefault(pid, {"score": 0.0})
        entry.update(vector_rank=rank, similarity=similarity)
        entry["score"] += 1 / (settings.RRF_CONSTANT + rank)
    best = sorted(merged.items(), key=lambda item: -item[1]["score"])[:k]
    if not best:
        return [], usage
    with db.library() as con:
        rows = {r["id"]: r for r in con.execute(
            _PASSAGE_SQL + f" WHERE p.id IN ({','.join('?' * len(best))})", [pid for pid, _ in best]).fetchall()}
    hits = [Hit(pid, r["document_id"], r["corpus_id"], r["file_name"], r["title"], r["section"], r["page"], r["kind"],
                r["text"], m["score"], m.get("keyword_rank"), m.get("vector_rank"), m.get("keyword_score"),
                m.get("similarity"))
            for pid, m in best if (r := rows.get(pid)) is not None]
    return hits, usage


def passage(passage_id: int) -> dict | None:
    """A passage as a dict with the Hit fields (score 0, no ranks), plus its node_id."""
    with db.library() as con:
        r = con.execute(_PASSAGE_SQL + " WHERE p.id=?", (passage_id,)).fetchone()
    if not r:
        return None
    hit = Hit(r["id"], r["document_id"], r["corpus_id"], r["file_name"], r["title"], r["section"], r["page"],
              r["kind"], r["text"], 0.0)
    return asdict(hit) | {"node_id": r["node_id"]}


def passages(passage_ids: list[int]) -> list[dict]:
    """Several passages (as `passage` gives them) in one query, in the order of the ids; ids not found are left out."""
    if not passage_ids:
        return []
    with db.library() as con:
        rows = {r["id"]: r for r in con.execute(
            _PASSAGE_SQL + f" WHERE p.id IN ({','.join('?' * len(passage_ids))})", list(passage_ids))}
    return [asdict(Hit(r["id"], r["document_id"], r["corpus_id"], r["file_name"], r["title"], r["section"], r["page"],
                       r["kind"], r["text"], 0.0)) | {"node_id": r["node_id"]}
            for pid in passage_ids if (r := rows.get(pid)) is not None]


def has_embeddings() -> bool:
    """True if any passage has an embedding (else every search is keyword-only)."""
    with db.library() as con:
        return con.execute("SELECT 1 FROM passages WHERE embedding IS NOT NULL LIMIT 1").fetchone() is not None


# --------------------------------------------------------------------------- files and pages

def file_path(document_id: str) -> Path:
    """The PDF of a document in library/ (raises ValueError for a path outside it)."""
    root = settings.LIBRARY_DIR.resolve()
    path = (root / document_id).resolve()
    if root not in path.parents:
        raise ValueError(f"not a library document: {document_id}")
    return path


def _fragments(text: str, words: int) -> list[str]:
    tokens = text.replace("\n", " ").split()
    return [" ".join(tokens[i:i + words]) for i in range(0, len(tokens), words)]


def highlight_rects(page: pymupdf.Page, text: str, max_chars: int = 1200) -> list[pymupdf.Rect]:
    """Rectangles of `text` on the page, searched in pieces of 7 words; a piece not found
    (it wraps over a line end, or a hyphen cuts a word) is searched in pieces of 3 words."""
    rects: list[pymupdf.Rect] = []
    for piece in _fragments(text[:max_chars], 7):
        found = page.search_for(piece) if len(piece) >= 8 else []
        if not found:
            for small in _fragments(piece, 3):
                if len(small) >= 8:
                    found += page.search_for(small)
        rects += found
    return rects


@lru_cache(maxsize=64)
def _render(path: str, mtime: float, page: int, highlight: str | None) -> tuple[bytes, list[list[float]]]:
    with pymupdf.open(path) as doc:
        p = doc[page - 1]
        rects = highlight_rects(p, highlight) if highlight else []
        for r in rects:
            p.draw_rect(r, color=None, fill=(1.0, 0.85, 0.3), fill_opacity=0.4, overlay=True)
        png = p.get_pixmap(dpi=DPI).tobytes("png")
        w, h = p.rect.width, p.rect.height
    return png, [[r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h] for r in rects]


def page_png(document_id: str, page: int, highlight: str | None = None) -> tuple[bytes, list[list[float]]]:
    """The page as PNG (with `highlight` marked) and the highlight rectangles in 0..1."""
    path = file_path(document_id)
    with pymupdf.open(path) as doc:
        if not 1 <= page <= doc.page_count:
            raise ValueError(f"page {page} out of range")
    return _render(str(path), path.stat().st_mtime, page, highlight or None)


def summary() -> dict:
    """Totals: documents, pages, words, nodes, passages, commentary and embedded passages."""
    with db.library() as con:
        d = con.execute("SELECT COUNT(*), COALESCE(SUM(pages),0), COALESCE(SUM(words),0) FROM documents").fetchone()
        p = con.execute("SELECT COUNT(*), COALESCE(SUM(kind='commentary'),0), COALESCE(SUM(embedding IS NOT NULL),0)"
                        " FROM passages").fetchone()
        n = con.execute("SELECT COUNT(*) FROM nodes").fetchone()
    return {"documents": d[0], "pages": d[1], "words": d[2], "nodes": n[0], "passages": p[0],
            "commentary_passages": p[1], "embedded_passages": p[2]}


def forget_caches() -> None:
    """Drop the in-memory vectors and page renders (after the library changed)."""
    _vectors.key = None
    _render.cache_clear()
