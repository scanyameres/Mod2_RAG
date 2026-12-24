# Proposal A — Evolve the current codebase: "compile the library, evaluate the project"

## 1. Summary

Keep the Python package, its UI-free logic modules, the calculator, templates, diagrams, fixed-number citations and the offline test suite. Change the two decisions that cause RC1–RC4: **applicability stops being searched for at question time and becomes data computed at ingest**, and **the project stops being a text blob and becomes a set of typed facts**. Ingest "compiles" each document into a section tree whose sections carry *scope predicates* ("applies if `use in ('office','public') and built_area_m2 > 2500`") and *requirement records* (value, unit, condition, check expression). A project is then evaluated deterministically: the same facts always give the same list, in milliseconds, with the reason for every inclusion and exclusion. The LLM is used where it is good — reading regulation text once at ingest, turning a brief into facts, answering free questions — and never decides completeness. Streamlit stays, contained: the slow work runs as persisted background runs, pages only render database state. Storage moves to one Postgres (Neon free tier, pgvector + full-text), behind `store.py`, which remains the only database module. Ceiling: Streamlit's rerun model and single process cap interactivity and scale; this is the right design for friends-and-early-customers, not for a paid multi-tenant SaaS, which would need a second UI.

## 2. Components and data model

**Library (compiled at ingest, shared):**
- `corpus(id, name, jurisdiction 'ES/CAT/Terrassa', domain 'building', language)`
- `document(id, corpus_id, title, edition, valid_from, valid_to, file_sha256, owner_id NULL=shared)`
- `section(id, document_id, parent_id, number '3.2', title, page_start, page_end, kind binding|commentary, text)`
- `passage(id, section_id, page, text, embedding vector, tsv)` — chunks never cross a section boundary
- `scope_rule(id, section_id, expr, quote, page, reviewed bool)` — applicability; inherited down the tree
- `requirement(id, section_id, text, quote, page, applies_if expr, check expr NULL, unit, kind)`
- `topic(id, domain, name, needed_if expr)` + `topic_coverage(topic_id, section_id)` — the map used for gaps (R3)

**Domain pack** (`packs/building.toml`, a text file the admin edits): fact definitions (name, type, unit, enum, question per language), topics, the jurisdiction tree. A new industry = a new pack, not new code.

**Projects (per user):** `user(id, email, role, spending_limit)`, `project(id, owner_id, name, pack, jurisdiction)`, `fact(project_id, name, value, source brief|user, source_quote, updated_at)`, `finding(project_id, section_id, requirement_id, status, reason, computed json, facts_hash)`, `message(project_id, role, content, citations json, cost)`, `deliverable(project_id, template, content, version)`, `run(id, project_id, kind, state, progress, cost)`.

**Key interfaces:**
```python
# rules.py — the calculator's safe AST evaluator, extended with comparisons, `in`, and/or/not
class Tri(Enum): TRUE, FALSE, UNKNOWN
def evaluate(expr: str, facts: Mapping[str, Value]) -> tuple[Tri, set[str]]   # missing fact names

# ingest.py
def outline(pdf: bytes) -> list[SectionDraft]          # bookmarks, else TOC page + heading matching
def compile_document(doc: DocumentDraft, pack: Pack, model: Model) -> CompileReport  # scope + requirements
def estimate(doc: DocumentDraft) -> Cost

# project.py
def extract_facts(text: str, pack: Pack, model: Model) -> list[Fact]
def assess(project_id: str) -> Assessment     # findings, decisive_unknowns, gaps; deterministic
def diff(before: Assessment, after: Assessment) -> list[Change]

# ask.py
def ask(project_id: str, question: str) -> Iterator[Event]   # streamed tokens + citations
```
`Model` is one small protocol (`complete`, `structured`, `embed`, `price`) with an OpenRouter and a fake implementation (N3, N4); LangChain shrinks to the tool loop in `ask.py` or goes entirely.

## 3. End to end

**Main job.** (1) The user pastes or attaches a brief → `extract_facts` (one structured call, ~3 s) → facts shown, each with the quote it came from. (2) `assess` evaluates every scope rule of the corpora on the project's jurisdiction path (Terrassa ⊂ Catalonia ⊂ Spain): TRUE → applies, FALSE → excluded with the quote, UNKNOWN → "to check". The facts that would flip the most UNKNOWNs are asked as a short form (R1) — e.g. "POUM zone of the plot?". Unknown never silently excludes: the failure mode is "to check", not "missing". (3) Requirements of applicable sections are evaluated: with a `check` expression and all inputs known → complies / does not comply, with formula and sources (R12); otherwise → to check. (4) Topics whose `needed_if` is TRUE but have no covering section → gaps ("Workplace sanitary facilities: not in the library", R3). (5) Templates are filled from findings; the LLM writes only connective prose, streamed. Changing a fact re-runs `assess` (< 200 ms) and shows `diff` (R6).

**Free question.** Retrieval is restricted to the project's applicable sections plus binding text by default; the model writes queries in the document's language; hits are expanded to their whole section (sections, not 1,000-character fragments); the answer streams with fixed citation numbers that link to `/app/static/<doc>.pdf#page=N`. The guard runs in parallel with the first retrieval instead of before it.

## 4. What disappears and what does not

Disappears: **RC1** (applicability is evaluated, not sampled; repeatable by construction — R2), **RC2** (structure, scope, edition and binding/commentary are columns — R8, R9), **RC3** (project and facts are entities — R1, R4, R6, R7), **RC4** (topic map — R3), **RC6** (Postgres; GitHub backup, `user_store.py`, `history_backup.py` deleted — N1), **RC7** (jurisdiction path + domain packs + `owner_id` on documents — R14, R16), **RC8** (no knobs; the model and limits are admin settings). Accounts move to Streamlit's native `st.login` (OIDC) with an email allowlist and a role column, removing `config.yaml` passwords and the cookie key (R17).

Does not disappear: **RC5** is contained, not solved — background runs + `st.fragment(run_every=…)` make the UI non-blocking and reload-safe, but every interaction is still a server round trip and a script rerun; rich editing (inline fact edits, highlighting a quote inside the PDF) stays clumsy. R10 is only partial: precedence by jurisdiction order and explicit "overrides" annotations, conflicts only when two requirements constrain the same quantity. The quality ceiling moves to **ingest**: a wrong scope predicate is a wrong answer for every project.

## 5. What gets harder / new risks

- Ingest becomes a real pipeline with an LLM in it, a review step (`reviewed` flag; the admin skims rules per document on the Library page) and a one-off cost per document.
- The fact schema is design work per domain; a badly chosen fact makes rules inexpressible.
- Many building requirements depend on design data (door widths, U-values) the brief does not hold; they stay "to check" — honest, but the "complies" column will be thin at first.
- External DB dependency (Neon free tier suspends; ~1 s cold wake).
- Private documents (R16) incur compile cost per user; must count against their spending limit.

## 6. Migration path (agent-hours)

1. **Gold set + eval harness** (3 h): hand-label applicable documents and ~60 key sections for three projects (Terrassa office, housing block, industrial warehouse); `uv run pytest -m eval` reports recall. Everything after is measured against it.
2. **Structure ingest** (8 h): `outline()` from bookmarks or TOC-guided heading matching; binding/commentary from font/colour with `pdfplumber`; section-bounded passages.
3. **Postgres store** (8 h): rewrite `store.py` on pgvector + `tsvector`; project tables; delete LanceDB, `user_store`, `history_backup`.
4. **Rules evaluator + pack** (4 h): extend `calculator.py`'s AST walker to three-valued logic; `packs/building.toml`.
5. **Compile the library** (10 h): scope and requirement extraction prompts, run on 16 PDFs, review against the gold set, iterate.
6. **Project engine** (8 h): facts, `assess`, decisive unknowns, gaps, diff.
7. **Ask** (5 h): scoped section retrieval, document-language queries, streaming, parallel guard.
8. **UI** (12 h): `page_chat.py` (1,215 lines) replaced by Project / Ask / Library pages; runs in threads persisted to `run`; static PDF deep links; `st.login`. Flow diagram, search-steps view, knobs, CSV export deleted.
9. **Deliverables + export** (4 h), **docs and cleanup** (4 h).

Total ≈ 66 agent-hours. Steps 1–2 and 4 are useful even if the rest is abandoned.

## 7. Riskiest assumptions and experiments

1. **An LLM can turn regulation text into scope predicates over a fixed fact schema with high recall.** Run step-5 extraction on DB SI, Dcc HR and the Codi d'Accessibilitat only; compare to hand labels for the office and housing projects. Pass: document recall 100 %, section recall ≥ 90 %, cost < $2. 2 h.
2. **Section structure and binding/commentary are recoverable from these PDFs.** On RITE and RSCIEI (no bookmarks), locate every TOC heading on its page; on 10 Dcc SI pages, separate commentary by font/colour with `pdfplumber`. Pass: ≥ 90 % headings on the right page, ≥ 95 % commentary lines classified. 2 h.
3. **Streamlit can meet N5 with background runs.** 80-line prototype: a 20 s job in a thread writing progress to a DB row, a fragment polling every 0.5 s, reload mid-run, second tab open. Pass: input never blocked, nothing lost on reload, first paint < 1 s warm. 1 h. If it fails, keep steps 1–7 and swap the UI for FastAPI + a thin web frontend — the logic modules make that a UI-only change.

## 8. Expected numbers

| | Today | Target |
|---|---|---|
| Applicable documents found (office brief) | 45–55 %, varies per run | ≥ 95 % (11/11), identical across runs |
| Applicable sections found (gold set) | not measured, ≈ 0.3 % of corpus seen | ≥ 90 %, rest flagged "to check" |
| First output after submitting a brief | ~3–7 s, answer at once at ~16 s | facts at ~3 s; full applicability list < 0.5 s after facts confirmed; free answers first token < 1.5 s |
| Cost per project analysis | $0.002–0.005 per (incomplete) answer | ~$0.01–0.03 (facts + prose); one-off library compile ≈ $10–30 |
| Hosting | $0 (loses data) | $0: Streamlit Community Cloud + Neon free (0.5 GB holds ~8.5k passages × 1,536-d easily) |
| Lines of app code | 4,600 (+736 translations) | ≈ 4,000: −1,700 (page, flow diagram, backup, user store, knobs), +1,100 (ingest, rules, project, ask, pages) |
