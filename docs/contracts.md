# Contracts between the areas of the app

Three areas are built side by side: **Library** (`library.py`, `ingest.py`, `build_library.py`, `web/routes_library.py`), **Ask** (`agent.py`, `conversations.py`, `prompts.py`, `calculator.py`, `diagrams.py`, `templates.py`, `export.py`, `guard.py`, `flow.py`, `web/routes_ask.py`) and **Dossier** (`dossier.py`, `seed_demo.py`, `web/routes_dossier.py`). The shared foundation is already in place and must not be changed by an area without saying so: `settings.py`, `config.py`, `db.py` (schemas of both databases), `llm.py`, `costs.py`, `runs.py`, `i18n.py`, `app_settings.py`, `users.py`, `backup.py`, `web/app.py`, `web/common.py`, `web/templates/base.html`, `web/static/app.css`, `web/static/app.js`.

Each area owns its own files: router module, templates `web/templates/<area>_*.html`, static files `web/static/<area>.css` / `<area>.js` (include them through `{% block head %}` / `{% block scripts %}`), translations `locales/{en,ca,de}/<area>.toml` (area = `ask`, `dossier`, `library`), tests `tests/test_<area>*.py`. Interface texts go through `t("<area>.<key>")` in all three languages; the Catalan and German texts must be real, idiomatic translations (the app's first users are architects in Catalonia).

## Library → used by Ask and Dossier (`rulebook.library`)

```python
@dataclass
class Corpus:
    id: str; name: str; names: dict; description: str; descriptions: dict
    jurisdiction: str; domain: str; position: int
    def label(self, lang: str) -> str        # name in that language, English otherwise
    def text(self, lang: str) -> str         # description in that language

def corpora() -> list[Corpus]                                   # in corpora.toml order
def corpora_for(jurisdiction: str, domain: str = "building") -> list[Corpus]
    # every corpus of the domain whose jurisdiction is a prefix of the path:
    # "es/ct/terrassa" → es, es/ct, es/ct/terrassa
def documents(corpus_ids: list[str] | None = None) -> list[dict]
    # id, corpus_id, file_name, title, pages, words, structure, nodes, passages, commentary_passages
def document(document_id: str) -> dict | None
def outline(document_id: str, max_depth: int = 2) -> list[dict]
    # pre-order: id, parent_id, depth, title, page_start, page_end
def node(node_id: int) -> dict | None                           # + document_id, path: list[str] (titles root → node)
def existing_nodes(node_ids: list[int]) -> set[int]              # those still in the library (after a rebuild)
def section_text(node_id: int, max_chars: int = settings.MAX_SECTION_CHARS) -> dict
    # {"node": node(...), "text": str with "[p. N]" page markers and commentary paragraphs
    #  prefixed "[commentary] ", "passage_ids": [int], "truncated": bool}
def scope_text(document_id: str, max_chars: int = 6000) -> str
    # the document's own statement of scope (e.g. "Ámbito de aplicación"), else its first pages
def own_parts(document_id: str, listed: list[int]) -> dict[int, dict]
    # for the check: node id → {"nodes": the nodes of its own text, "chars"}; a listed section's
    # own text leaves out the subtrees of the other listed sections
def nodes_text(node_ids: list[int], max_chars: int = settings.MAX_SECTION_CHARS) -> str
@dataclass
class Hit:
    passage_id: int; document_id: str; corpus_id: str; file_name: str; title: str
    section: str; page: int; kind: str; text: str; score: float
    keyword_rank: int | None; vector_rank: int | None
    keyword_score: float | None; similarity: float | None
def search(query: str, corpus_ids: list[str], hybrid: bool = True, k: int = settings.TOP_K,
           document_ids: list[str] | None = None) -> tuple[list[Hit], list[Usage]]
    # FTS5 keyword ranking + (if hybrid and embeddings exist) vector ranking, merged by RRF;
    # filtered by corpus (and documents) before ranking. Usage = the query embedding request(s).
def passage(passage_id: int) -> dict | None                     # Hit fields as a dict, + node_id
def passages(passage_ids: list[int]) -> list[dict]               # the same, one query, in the ids' order
def has_embeddings() -> bool                                     # False: every search is keyword-only
def forget_caches() -> None                                      # after the library changed (ingest calls it)
def file_path(document_id: str) -> Path
def page_png(document_id: str, page: int, highlight: str | None = None) -> tuple[bytes, list[list[float]]]
    # the page rendered as PNG and the highlight rectangles as [x0, y0, x1, y1] in 0..1 of the page
def summary() -> dict                                            # documents, pages, passages, words
```

Source viewer (owned by Library, used by every area): `GET /source/{passage_id}` returns an HTML fragment (for a drawer/dialog, `?full=1` a full page) showing the passage's page with the passage highlighted, the passage text, document/section/page, a link to the whole PDF at that page (`/library/file/{document_id}#page=N`) and a download. Any area shows a reference as a button/link with `hx-get="/source/{passage_id}"` targeting a drawer `#drawer`, or opens `/source/{id}?full=1`.

## Dossier → used by Ask (`rulebook.dossier`)

```python
def context(project_id: int, lang: str) -> str
    # text for the system prompt of an answer: confirmed facts, missing decisive facts,
    # documents and sections that apply (titles + node ids), excluded documents with reason,
    # the user's review (needs action, notes), requirements the check found unmet, gaps.
    # "" if the project has no analysis yet.
def decisions(project_id: int) -> dict[str, dict]
    # document_id → {verdict, reason, quote, facts_used, sections} (the model's decisions).
    # Ask searches the switched-on corpora minus excluded_documents(), so documents added
    # later are searched.
def excluded_documents(project_id: int) -> set[str]
    # documents excluded by their own scope or by the user's call: Ask does not search them
def project(project_id: int) -> dict | None                     # the projects row as dict
def projects_for(owner_id: int | None, session_id: str | None) -> list[dict]
```

## Ask → used by the dossier pages

`GET /ask?project=<id>` opens a new conversation bound to the project (its dossier is the context of every answer). `GET /c/{id}` shows a conversation.

## Conventions

- Logic modules never import from `rulebook.web`; pages only draw.
- Every paid request is written with `costs.record(...)` (account "user" for people's work, "library" for ingesting documents), with the run, conversation or project id.
- Long work goes through `runs.start(kind, work, ...)`; pages follow it with `Rulebook.follow(runId, handlers)` (static/app.js) and never block.
- Access: `visitor.owns(row)` for projects and conversations; admin-only actions use `require_admin`.
- Tests run offline with the FakeLLM installed by `tests/conftest.py` (fresh temporary databases per test).
