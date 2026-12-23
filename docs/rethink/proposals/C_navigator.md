# Proposal C — Navigator: navigate the map, don't retrieve chunks

## 1. Summary

Every document becomes a **tree of nodes** (part → section → article, page and character spans, `kind` = normative / commentary / annex, a one-line scope summary and an "applies when" sentence), built once at ingest from bookmarks or by a model. The project is a **dossier** in a database: facts, a decision for *every* node in scope, extracted requirements, findings, gaps, deliverables. The main job is not a chat turn but a **background run that walks the map**: derive scope → triage every document → triage every node (with a recorded reason) → open applicable nodes whole → extract and evaluate requirements. Completeness becomes an invariant the code checks (`#decisions == #nodes in scope`), not something a model hopes for. Free questions use the same tools (`map`, `open`, `find`), starting from the dossier. Stack: **FastAPI + SQLite (FTS5, sqlite-vec) + HTMX/SSE + PDF.js**, one Python process with an in-process job runner, on a €5/month VPS with Litestream backup to object storage. LanceDB, Streamlit, LangChain and GitHub-as-database go.

Measured today: 9 of 16 PDFs have bookmarks (1,484 entries, depth up to 8); 7 (all SE, Dcc HE, POUM; ≈ 930 pages) have none. Expected full map ≈ 2,500–3,000 nodes.

## 2. Components and data model

```
ingest/      pdf → pages → tree (bookmarks | model) → node text, kind, summary, applies_when
library/     corpora, documents, nodes; map_view(); open_node(); find() (FTS5 + vectors)
dossier/     projects, facts, decisions, requirements, findings, gaps, runs
engine/      analyse() walk, ask() agent, cache keys, invariants
llm/         Model protocol: OpenRouter adapter + FakeModel (tests)
web/         FastAPI routes, Jinja/HTMX pages, SSE event stream, PDF.js viewer
```

Entities (SQLite): `Corpus(id, jurisdiction_path "ES/CT/Terrassa", domain)`, `Document(id, corpus, title, edition, valid_from/to, sha, toc_source)`, `Node(id, doc, parent, label "DB SI 3", title, page_start/end, char_start/end, tokens, kind, summary, applies_when)`, `Project(id, owner, jurisdiction_path, domain)`, `Fact(project, key, value, unit, source, confirmed)`, `Decision(project, node, verdict applies|not_applicable|inherited|uncertain, reason, facts_used[], cache_key, run)`, `Requirement(id, node, text, quote_span, parameter, op, value, unit, conditions)` — **library-level, project-independent**, `Finding(project, requirement, status, computation, facts_used[])`, `Gap(project, topic, reason)`, `Run(id, project, status, progress, cost)`, `Message`, `Deliverable`, `User`, `Spend`. A domain pack has a `topics.toml` checklist (structure, fire, accessibility, acoustics, energy, hygiene, installations, workplace, planning…).

```python
class Model(Protocol):
    async def call(self, prefix: list[Block], messages: list[Msg], *,
                   schema: type[BaseModel] | None = None, tools: list[Tool] = ()) -> Reply  # prefix is cached
def build_tree(doc: Document, pdf: Path, model: Model) -> list[Node]
def map_view(scope: Scope, under: NodeId | None = None, depth: int = 2) -> str   # compact, id-addressed
def open_node(node: NodeId, max_tokens: int = 30_000) -> NodeText                   # whole section, page anchors
def find(query: str, scope: Scope, k: int = 10) -> list[Hit]                       # secondary
async def analyse(project: ProjectId) -> AsyncIterator[Event]                       # resumable
def stale_nodes(project: ProjectId, changed: set[FactKey]) -> set[NodeId]           # R6
```

## 3. How it works

**Main job.** (1) The user pastes a brief or attaches files; one call extracts facts with source spans; the dossier shows them and asks only for facts the domain pack marks decisive (use, area, height, occupancy, zone, new/existing). (2) Scope is deterministic: `jurisdiction_path` prefixes select corpora (municipality ⊂ region ⊂ country ⊂ EU). (3) **Document triage**: one call over document cards (≈ 200 tokens each) → verdict + reason per document. (4) **Node triage** per applicable document: prefix = instructions + facts (cached); body = that document's tree; output = a verdict for every top-level node id, recursing only into `applies`/`uncertain` nodes; a `not_applicable` parent covers its subtree as `inherited`. Schema validation rejects any reply missing an id; the run retries until the invariant holds. `uncertain` counts as applies, status "to check". (5) **Read**: open applicable leaves whole (batched ≤ 30k tokens per call, 8 in parallel); requirements are extracted once per node and stored at library level, so the next project reuses them. (6) **Evaluate**: conditions and values checked against facts — arithmetic in Python, not in the model (R12). (7) **Gaps**: every topic in `topics.toml` must be covered by ≥ 1 applicable node, else a Gap row (R3). Each step streams events over SSE; results appear as they land; the run resumes after a restart because every decision is a row.

Every model decision is cached under `hash(node_text, facts_used, prompt_version, model)`, temperature 0. Same facts → same rows (R2). A fact change invalidates only decisions whose `facts_used` contains it (R6), and the UI shows the diff.

**Free question.** Agent with tools `map`, `open`, `find`, `facts`. Cached prefix: instructions + facts + document cards + the dossier's applicable-node list. "Minimum stair width?" → the dossier already says SI 3 applies → `open(SI 3.4)` → answer with quoted span and page link. `find` (FTS5 over original language + English summaries) is for "where is the word X". Tokens stream; a status event appears in < 300 ms.

## 4. What disappears

- **RC1** gone by construction: every node is triaged and recorded; coverage is a SQL count. Errors become "looked and misjudged, with a reason you can read", not "never looked".
- **RC2** gone: scope clauses, hierarchy, `kind`, edition are columns; whole sections are read in context; R8/R9 become rendering. Cross-language mismatch disappears (navigation by ids, not BM25 on English queries).
- **RC3** gone: the dossier is the unit of work (R1, R4, R6, R7, R20).
- **RC4** gone: topic checklist vs coverage (R3).
- **RC5** gone: server-rendered HTMX + SSE, URLs per project / node / page; no reruns, nothing blocks (N5).
- **RC6** gone: SQLite + Litestream, PDFs in object storage (N1, R13).
- **RC7** mostly gone: jurisdiction paths + domain packs + private corpora per owner (R14, R16).
- **RC8** gone: no knobs; the walk is fixed.
- **Not solved**: R10 precedence needs explicit `overrides` links between nodes (extracted at ingest, reviewed by admin) — partly manual. Triage correctness is still a model judgement.

## 5. What gets harder / risks

- **Ingest is now a product**: model-built trees for 7 PDFs can invent headings or pages → validate each heading by string match on its stated page; split huge unstructured nodes into page-window pseudo-nodes.
- **A run costs ~300× a chat answer** (≈ $0.5–1.5 vs $0.003): spend limits must budget runs; the library-level requirement cache is what keeps the second project cheap.
- Commentary/normative separation in Dcc PDFs depends on layout cues (font, colour) — may need per-publisher rules.
- Long reads: "lost in the middle" → cap reads at 30k tokens.
- Reproducibility across model upgrades: stored results stay; re-runs after `prompt_version`/model change will differ and must be shown as a diff.
- More moving parts than a chat: job runner, invariants, cache invalidation.

## 6. Build order (agent-hours)

1. Ingest + tree builder + node viewer (PDF.js page/highlight) — 10 h. **Gate: experiment 1.**
2. SQLite schema, library API, FTS5/vectors, Model protocol + FakeModel — 6 h.
3. Triage walk + invariant + cache + SSE progress — 10 h. **Gate: experiment 2.**
4. Read/extract/evaluate + gaps — 8 h. **Gate: experiment 3.**
5. Free-question agent — 5 h. 6. Dossier UI, facts editor, diff on change — 10 h.
7. Auth (invited users, admin), spend, i18n files — 5 h. 8. Deliverables/export — 5 h.
9. Deploy (Docker, VPS, Litestream), eval harness with gold project — 5 h.

≈ 65 agent-hours. No data migration; demo accounts recreated by the admin.

## 7. Riskiest assumptions and experiments

1. **A model can build reliable trees for bookmark-less PDFs.** Run Haiku on POUM Terrassa (244 p) and DB SE-C (165 p): page-wise first lines + font sizes → tree. Measure against a hand-checked ToC of 3 chapters: heading recall ≥ 95 %, page exact ≥ 95 %, cost < $0.50/document.
2. **Tree-level triage finds what applies, stably.** Give the 16 document cards and the trees of DB SI, DB SUA and Codi d'Accessibilitat (780 bookmarks) plus the office brief's facts to Haiku and Sonnet, 3 runs each. Measure document recall vs the 11-document gold list (target 11/11, today 5–6), section recall vs a hand-labelled gold list (≥ 95 %), run-to-run disagreement (≤ 2 % of nodes), tokens.
3. **Reading applicable nodes whole is affordable.** Count tokens of the nodes marked applicable in experiment 2; run extraction on SI + SUA; extrapolate. Target: full analysis ≤ $1.50 (Sonnet) / ≤ $0.40 (Haiku), ≤ 5 min wall-clock with 8 parallel calls.

## 8. Expected numbers

| | Today | Navigator |
|---|---|---|
| Applicable documents found (office brief) | 45–55 %, varies | ≥ 95 %, identical across reruns (every node recorded) |
| First visible output | 2.8–7.3 s | < 0.3 s (status event); facts in ~5 s; document verdicts ~15 s |
| Full analysis | n/a (one 16 s chat turn) | 2–5 min background, results stream in |
| Cost per analysis | $0.003 (incomplete) | Map ≈ 100k tokens total, read ≈ 150–300k tokens of applicable text: ≈ $0.8–1.5 Sonnet, $0.2–0.4 Haiku; ≈ 50 % less for later projects (requirement cache, cached prefixes) |
| Free question | $0.002–0.005, 8–22 s | $0.003–0.01, first token ~2 s |
| One-time ingest | — | ≈ $2–4 for 1.3M tokens (summaries + 7 trees) |
| Hosting | free (data lost on restart) | ≈ €5/month VPS + free object storage tier |
| Code | 4,600 lines | ≈ 3,500 Python + 1,000 templates/JS |
