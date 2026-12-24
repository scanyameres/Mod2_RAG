# 3. Designs explored, experiments, recommendation

## Four independent proposals (full text in `proposals/`)

| | A Evolve | B Compile | C Navigate | D Platform |
|---|---|---|---|---|
| Knowledge | LLM compiles scope predicates; rule engine evaluates | LLM compiles requirements + formal conditions over a typed fact vocabulary; deterministic `evaluate()` | Document trees; LLM triages every node against the project facts, decisions recorded and cached | Like B (conditions in JSON), focus elsewhere |
| Project | typed facts | typed facts, versioned | dossier: facts, decisions, findings, gaps | versioned facts, analyses, diffs |
| State / UI | Streamlit kept, background jobs + polling | FastAPI + HTMX + SSE | FastAPI + HTMX + SSE | **Durable runs with an append-only event log**, SSE resume; React SPA |
| Store | Postgres (Neon free) | SQLite + Litestream | SQLite (FTS5, sqlite-vec) + Litestream | Postgres for everything (queue, blobs, vectors, RLS) |
| Est. effort | 66 h | 70 h | 65 h | 70 h |
| Disappears | RC1–4, RC6–8; RC5 only contained | RC1–8 if extraction is right | RC1–8 | RC5–8; RC1–4 "possible" |
| Gets harder | Streamlit ceiling; predicate review | **silent misses** from wrong conditions; admin review 6–10 h; fact vocabulary per domain | ingest pipeline; run cost ≫ chat | two languages, VPS ops, Docker for tests |

They converge on four things, which are therefore the core of any good answer: **(1) keep the documents' structure, (2) make the project a persistent object with facts, (3) decide applicability systematically, not by search, (4) run long work as server-side jobs the UI subscribes to.** They differ on *how* applicability is decided — formal conditions (A, B, D) vs. recorded model judgement over the map (C) — so that is what I tested.

## Experiments (real API, Claude Haiku 5.5 unless said; scripts and raw JSON in the scratchpad)

| # | Assumption | Result | Verdict |
|---|---|---|---|
| E1a | One call with the whole library outline can list everything that applies | Output hit the 16k-token limit after 75 s; recall 9 % | ✗ One big call doesn't scale |
| E1b | **Per-document triage** over the outline (16 parallel calls) finds all applicable documents | **11/11 documents, 0 false positives, in 3 of 3 runs** (Haiku ×2, Sonnet ×1). 15 s wall, **$0.016** (Haiku) / $0.25 (Sonnet). ~370 of 1,345 sections marked applicable; section-level agreement between two Haiku runs: Jaccard 0.77 | ✓ The map solves RC1. Section-level choices still vary between runs, so decisions must be **stored**, not recomputed |
| E1c | The model can name what the library lacks | One call, $0.03: 11 concrete gaps (RD 486/1997 workplaces — the toilets question —, Código Estructural for concrete, REBT, RIPCI, RD 390/2021 …) | ✓ R3 is cheap |
| E2a | Extract requirements from 6–8 pages in one call | Output cut at 16k tokens | Requirements are dense |
| E2b | Extract from 2-page windows with formal conditions | 53 requirements from 4 pages (**≈ 13 per page → ≈ 27,000 for the library**); verbatim quotes 89 %; **conditions expressible over a generic fact set: 9 %**, fuzzy 40 %, rest unconditional; commentary recognised: 0 % | ✗ for B's core: formal conditions cover too little, and 27k items can't be reviewed. ✓ quotes, with a fuzzy-match repair step |
| E3 | Layout tells binding text from commentary, and quotes can be highlighted | Dcc SI: body text 10 pt, tables 9 pt, commentary 8 pt (PyMuPDF spans). `search_for(quote)` → 4 rectangles in 4 ms; whole 125-page PDF parsed in 0.36 s | ✓ R8, R9 deterministic, per publisher |

**Conclusion:** applicability is best decided like C (structure + model judgement, recorded with reasons and the facts used), not like B (formal conditions). Requirement extraction is useful but must be scoped: done per section, on demand, cached for the whole library.

## Recommendation: "The project dossier"

One sentence: **a project is a durable dossier; the library is a map of structured documents; every long action is a run that writes rows and events; the UI only renders rows and follows events.**

### Components (one Python process, one database file)

| Module | Job |
|---|---|
| `ingest/` | PDF → pages (PyMuPDF: text, font sizes, positions) → **tree** (bookmarks, else a model proposes headings that are verified by string match on their page) → nodes with `kind` (normative / commentary / annex by layout rules per publisher), page and character spans, a one-line summary. Shows cost first. |
| `library/` | corpora on a jurisdiction path (`es/ct/terrassa`) and a domain; documents with edition and validity; `map(scope)`, `open(node)`, `find(query)` (FTS5 + sqlite-vec, query translated into the corpus language). |
| `dossier/` | projects, facts (with source span), **decisions** (node → applies / not applicable / to check, reason, facts used), findings (requirement-level checks), gaps, deliverables, messages. |
| `runs/` | `Run` + append-only `RunEvent` rows; an in-process worker pool; SSE endpoint that replays from `Last-Event-ID`. Every long action is a run: ingest, analyse, extract, answer, write deliverable. |
| `llm/` | a 100-line provider interface (`complete`, `stream`, `structured`, `embed`) over OpenAI-compatible HTTP; every call written to a cost ledger; `FakeModel` for tests. No LangChain. |
| `web/` | FastAPI + Jinja templates + HTMX + SSE; PDF.js viewer with highlight; i18n from one file per language. |
| `packs/` | per domain, text files: the decisive facts to ask for (`facts.toml`), the topic checklist for gaps (`topics.toml`), document templates (`templates.toml`). A new industry = a new pack. |

Store: **SQLite** (WAL) with FTS5 and sqlite-vec, PDFs on disk, backed up continuously with **Litestream** to object storage. Host: one small VPS (≈ €5/month) with Docker + Caddy. One `store.py`-style repository layer keeps the door open to Postgres if it ever has many concurrent users.

### The main job

1. **Facts** (run `extract_facts`): the brief → facts with their source span; the pack's decisive facts that are missing become 2–5 questions.
2. **Scope** (no model): the project's location and domain select corpora by path prefix (`es/ct/terrassa` → Terrassa + Catalonia + Spain + EU).
3. **Triage** (run `analyse`, ~15 s, ~$0.02): one call per document over its tree → decision per node with reason and the facts it used. A node marked not applicable covers its subtree. The code checks that every node in scope has a decision (completeness is an invariant, not a hope). Decisions are **stored**: the same facts give the same dossier; when a fact changes, only decisions that used it are redone and shown as a diff (R6).
4. **Requirements** (run `extract`, background, on demand per section): the section's normative text → requirements with verbatim quotes (verified, fuzzy-repaired), cached library-wide, so the next project reads them for free.
5. **Check** (on demand per section, or "check all" as a background run): the model sets each requirement's status against the facts; every number via the calculator; result stored as findings with citations.
6. **Gaps**: pack topics not covered by any applicable node, plus the model's list of regulations missing from the library.
7. **Deliverables**: templates filled from facts, decisions and findings; Markdown/DOCX/PDF.

Free questions use the same tools (`map`, `open`, `find`, `facts`), start from the dossier's applicable nodes, and stream tokens. The guard runs in parallel with the first step instead of before it.

### What disappears, and what does not

- RC1 (incomplete), RC2 (structure lost), RC3 (no project), RC4 (silent gaps): **by construction** — every node in scope is looked at and the decision is a row you can read.
- RC5 (UI state): **gone** — the UI renders rows and follows run events; a reload, a second tab or a server restart replays the log; nothing is locked; every project, decision and cited span has a URL.
- RC6 (git as database): **gone** — one database file with point-in-time backup.
- RC7 (one corpus): **gone** — corpora, jurisdiction paths, domains and private documents are columns.
- RC8 (knobs): **gone** — no retrieval settings anywhere.
- **Not solved:** the model can still misjudge a node (but with a written reason the user can contest, and "to check" when unsure); precedence between rules (R10) needs `overrides` links proposed at ingest and confirmed by the admin; scanned PDFs need OCR.

### Simple, not too simple — what I removed

LangChain, LanceDB, Streamlit, GitHub backup, React/TypeScript, a separate worker service, Postgres, Redis, formal condition languages, user-facing knobs, the flow diagram. What remains is one process, one database file, one event log, one provider interface — and the project dossier as the single idea the UI is built around.

## Red team: what a fresh reviewer found, and what changed

A fresh subagent attacked this recommendation (verdict: **modify** — the core is right, the confidence is not yet earned). Accepted changes:

| Finding | Change |
|---|---|
| The 11/11 is circular: my own gold list, an invented brief that names its topics, document-level recall readable from titles | **Independent gold set first**: one architect friend labels 4–5 real anonymised briefs (a terse one, a change of use, housing, industrial, another municipality) at section level. Metric: recall with a missed applicable section weighted 5× a false inclusion; stability over 5 runs; fact-perturbation tests (height crossing 14 / 15 / 28 m). |
| "Not applicable" judged from titles hides whole subtrees, while real scope sits in introductions, tables and annex lists (radon municipalities, lightning Ne/Na) | **Asymmetric rule**: "not applicable" needs a verbatim exclusion quote, checked by string match; otherwise "to check". Each document's scope clause goes into its triage prompt. The tree is walked level by level. |
| Stored decisions are cached, not repeatable (section Jaccard 0.77); self-reported `facts_used` can miss a dependency; models get retired | **3 passes, majority vote**: disagreement becomes "to check", shown as such. Diffs show only stable changes. Each result pins (prompt, model, edition); a model change is shown as a review, not a silent diff. |
| Facts that come from location and date are missing (POUM zone, climate/wind zone, which edition applies by licence date) | **Derived facts**: lookup tables extracted once at ingest, with their citation, evaluated in Python. Ask explicitly for the zone (*clau*) and the licence date. |
| Requirement extraction + "check all" ≈ 7,700 requirements per project, mostly "to check"; slow (12–23 s/page); commentary detection 0 % from text | **Phase 2.** Version 1 = triage + scoped Ask + report skeleton. Later: extraction precomputed at ingest from the admin's budget, commentary filtered by layout first. |
| The weekly use is questions while drawing; the dossier is used once per project | **Ask is the main screen**, scoped by the dossier; the dossier is its context. |
| 65 h of building before any user sees anything | **Validate first** with static HTML dossiers generated by scripts for 2–3 real projects of friends. |
| Costs: an analysis on a $1 user limit; library work billed to whoever triggers it | **Two ledgers**: library (admin) and project (user). Cost shown before every run. |
| Raw brief in the triage prompt = injection path; a shared decision cache can leak project details between users | Triage sees **only facts the user confirmed**; cache keys carry the owner when private data is involved; OpenRouter zero-data-retention providers. |
| Generalisation is premature; in other domains the binding detail is in copyrighted standards | **One hard-coded pack** (building, Spain) for now; private documents planned in, not "later"; add **Spanish** to the UI. |
| Simplify | Drop embeddings / sqlite-vec (FTS5 + tree navigation; add vectors only if the evaluation shows misses), the separate guard call, DOCX and German in v1, token-level event log (persist status events and finished messages; stream tokens from memory). Nightly `sqlite3 .backup` to object storage + tested restore instead of Litestream. A managed host with a volume (Fly.io) instead of running a VPS. |

Rejected: nothing material. I keep C's architecture as the target and A's ordering (each step useful even if the next is never built) as the migration shape.

## Experiment after the red team

| # | Assumption | Result | Verdict |
|---|---|---|---|
| E4 | Triage works on a terse real-world brief, and majority voting stabilises sections | Brief: one Catalan sentence (a 120 m² shop becomes a café, change of use). Documents: 8/8 applicable found in 5 of 6 single runs (one missed HS), 8/8 with a majority of 3 in both trials. SE and SE-AE were always included (defensible: the use loads change). Sections: single-run Jaccard 0.83; **two independent majority-of-3 sets agree only 0.77**. 28 of 205 sections disputed. $0.015 per pass | ✓ documents, robust even with a terse brief. ✗ **voting does not stabilise sections**: the instability comes from triaging by title, not from random noise. Hence the quoted-exclusion rule, the scope clause in the prompt and the level-by-level walk, measured on the gold set in step 0 |
