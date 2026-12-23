# Proposal D: the product platform, done right

## 1. Summary

A real web product built from four boring parts: **Postgres** (the only store: users, orgs, library structure, passages with `pgvector` and `tsvector`, projects, facts, findings, conversations, the cost ledger, the job queue and the PDFs themselves), a **FastAPI** API, a **Python worker** (same codebase and image), and a **React + TypeScript SPA**. The central idea is that **every long-running action is a durable `run` with an append-only event log in Postgres**. The worker executes it. The browser subscribes over SSE and can resume from any event id. The server holds the truth and the client only caches it, keyed by URL. Reloading, closing the tab, or two tabs at once all simply replay the same log. Knowledge is structured once, at ingest time (section tree → requirements with conditions over project facts), so "what applies" becomes a deterministic query and not something the model has to search for. Hosting is one Hetzner VPS with Docker Compose and Caddy, plus continuous WAL backup to object storage. Total ≈ €10/month.

## 2. Components and data model

| Component | Why it exists | Replaces |
|---|---|---|
| Postgres 17 + pgvector + ltree | One transactional store and one backup. Hybrid search, the queue (`SKIP LOCKED`) and pub/sub (`LISTEN/NOTIFY`) need no extra services | LanceDB, JSON files, GitHub backup repo, `config.yaml`, `app_settings.json` |
| FastAPI (`api`) | HTTP + SSE, auth, tenancy; publishes OpenAPI | Streamlit pages |
| Worker (`worker`) | Runs ingestion, analysis and answers; can restart without hurting the UI | in-request agent loop |
| `llm/` provider interface | `complete()`, `stream()`, `structured()`, `embed()` over OpenAI-compatible HTTP (`httpx`). Every call writes to `llm_call`. A `FakeProvider` serves the tests | LangChain (15.8 s of imports, and the tool loop is opaque) |
| React SPA (Vite, TanStack Router + Query, PDF.js, i18next) | Types are generated from OpenAPI, so front/back contract drift fails at compile time | 1,215-line `page_chat.py` + CSS hacks |
| Caddy | Automatic TLS, serves the SPA, no buffering on SSE | — |

**Entities** (tables marked * carry `org_id`, and Postgres row-level security enforces it via `SET app.org_id` per transaction):
- `user`, `org`, `membership(role: owner|member)`, `user.is_admin`, `session` (server-side, httpOnly cookie), `invite`. Every user gets a personal org from day 1, so adding teams later needs no migration.
- `corpus(jurisdiction ltree 'eu.es.ct.terrassa', domain, org_id NULL=shared)` → `document*(edition, valid_from/to, sha256, bytes bytea, status)` → `section(tree via parent_id, number, title, kind: normative|commentary|annex, scope_text, page span)` → `passage(text, page, char span, quads jsonb, embedding vector, tsv tsvector per language)`.
- `requirement(section, topic, obligation, condition jsonb over fact keys, value/formula)`, `topic(domain taxonomy, e.g. fire.evacuation)` for gaps.
- `project*(name, jurisdiction, domain)`, `fact_version*(project, n, facts jsonb, provenance jsonb)`, `analysis*(project, fact_version, library_version)` → `finding(requirement|section, applies yes|no|unknown, reason_fact_keys, status, computed, formula)`.
- `conversation*(project?)` → `message` → `citation(passage, quote span)`; `deliverable*`.
- `run*(kind, status, input, cancel_requested)` → `run_event(seq, type, payload)`; `llm_call*(user, run, model, tokens, cost_usd, ms)`.

**Key endpoints:** `POST /auth/login|logout`, `GET /me`; `GET/POST /projects`, `PATCH /projects/{id}/facts` (new version + analysis run); `GET /projects/{id}/analyses/{a}/findings?diff={b}`; `POST /conversations/{id}/messages` → `{message_id, run_id}`; `GET /runs/{id}/events` (SSE, `Last-Event-ID`), `POST /runs/{id}/cancel`; `GET /documents/{id}/file`, `GET /passages/{id}` (page + quads); admin: `POST /corpora/{id}/documents` → estimate → `POST …/ingest` (run); `GET /usage?user=`. **Deep links** are plain routes: `/p/{project}/findings/{finding}`, `/doc/{doc}?page=37&hl={passage}`.

## 3. How it works end to end

**Main job.** The user creates a project, types a description and attaches a brief. That starts an `extract_facts` run that streams facts with their source spans. The UI shows each fact as it arrives and lists the missing facts that matter: the fact keys named by conditions of in-scope requirements that are still unset. When the user saves, a new `fact_version` is written and an `analyze` run starts. Scope comes from `project.jurisdiction` via ltree ancestry (`terrassa ⊂ ct ⊂ es ⊂ eu`) plus domain and the editions valid at that time. Conditions are evaluated in Python (deterministic, no LLM, milliseconds). `unknown` results become questions. Exact values are computed by a small expression evaluator (R12). Topics of the domain taxonomy that have no covering requirement become gaps (R3). The result is stored as `finding` rows. Same facts + same `library_version` → identical findings (R2), and `?diff=` between two analyses answers R6. An LLM is used only for the optional per-finding explanation, and it is cached.

**Free question.** `POST message` returns at once with `run_id`. The worker emits `status` within ~100 ms ("Searching SI 3 …"). The guard runs *in parallel* with retrieval. Retrieval is one SQL query: vector + full text fused by RRF, filtered by the project's corpora, `kind`, and validity. The question is rewritten into each corpus language before the keyword part runs, which fixes the English-against-Catalan miss. Token deltas are batched every ~80 ms into `run_event` rows and `NOTIFY`'d. The SSE handler listens and forwards. **On reload** the SPA reads the URL, fetches the message, sees `run.status=running`, and reconnects with `Last-Event-ID`. Nothing is lost, and the input stays usable because the answer belongs to the server. If the worker dies, a lease timeout marks the run `failed` with a retry button.

## 4. What disappears, what does not

- **RC5 gone:** no reruns, locking, CSS hacks or iframes. Streaming, cancel, deep links and multiple tabs come free. Stale UI state becomes cache invalidation keyed on `run.completed` events (N5).
- **RC6 gone:** one durable database with point-in-time recovery. No commit per answer, no token, no second repo (N1, R17).
- **RC7 gone:** jurisdiction ltree, domain, org-scoped corpora and private documents are columns, not folders (R14, R16).
- **RC8 gone:** no knobs. Retrieval parameters live in code; the model is an admin setting.
- **Cost drift gone:** the ledger is the single source. Limit = `SUM(cost_usd)`, checked before a run is queued (R18).
- **Cross-tenant leaks** are blocked by RLS, not by care.
- **RC1–RC4 become possible, not guaranteed.** The schema carries structure, scope, kind and conditions, but extraction quality decides recall. **Not solved by the platform:** PDFs without bookmarks, commented editions where commentary is not marked up, hallucination, and legal liability.

## 5. What gets harder / new risks

- Two languages (Python + TS) and a build step. The maintainer has to read React. This is mitigated by generated types and a small set of screens (~8).
- A VPS to run: OS updates, disk, restore drills. Deploys stop being `git push`; they become a GitHub Action that runs `docker compose pull && up`.
- Tests need Postgres. A disposable container (`testcontainers`) is still offline and has no API key, but it needs Docker.
- Ingest-time requirement extraction is a real pipeline with real cost, and it needs an admin review screen.
- RLS and SSE through proxies are details that are easy to get subtly wrong.

## 6. Build order (agent-hours)

1. Schema + migrations (Alembic), RLS, auth/invites, `llm/` with Fake + OpenRouter: **6 h**
2. Ingestion run: PDF → sections (bookmarks, then heading fallback) → passages + quads → embeddings, with a cost estimate first: **8 h**
3. Runs/events/SSE + worker + cancel + lease: **5 h**
4. Free-question answer pipeline with citations: **6 h**
5. SPA shell, i18n, auth, chat with resume, PDF viewer with highlight: **12 h**
6. Requirement + scope extraction and admin review: **10 h**
7. Projects: facts extraction, analysis, findings, diff, gaps: **12 h**
8. Deliverables/export, usage page, admin settings: **6 h**
9. Deploy (Compose, Caddy, WAL-G to B2, restore drill), CI: **5 h**

Total ≈ **70 agent-hours**. Steps 1–5 already make a better product than today.

## 7. Riskiest assumptions and experiments

1. **Requirements with fact conditions can be extracted at ingest with ≥ 90 % applicable-document recall.** Run Haiku over DB SI, DB HR and the Decret d'Habitabilitat to extract scope clauses and conditions. Evaluate them against the sample office facts and compare with the hand list of 11 documents. Also measure cost per 100 pages and the rate of wrong conditions.
2. **Postgres hybrid search is fast enough with filters.** Copy the 8,540 LanceDB chunks into pgvector (HNSW) + tsvector (`spanish`/`catalan` configs), then replicate them ×50 synthetically. Target p95 < 80 ms with ltree + kind filters.
3. **Durable runs give < 300 ms to first status and lossless resume.** Build a 200-line spike (FastAPI SSE + LISTEN/NOTIFY + Caddy). Reload mid-stream, kill the worker mid-stream, open two tabs. Measure the first event and check that the text is byte-identical after resume.

## 8. Expected numbers

| | Today | Target |
|---|---|---|
| First visible output | 2.8–7.3 s | < 0.3 s (status); first answer token 1.5–3 s |
| Project applicability | ~50 % recall, varies per run | ≥ 90 %, identical per fact version, analysis < 1 s after extraction |
| Cold start | 28 s | < 3 s (no LangChain, API and worker kept warm) |
| Hosting | free, loses data | ≈ €10/month: Hetzner CX32 €6.8 + B2 backups ~$1 + domain ~$1 |
| Code | 4,600 Python | backend ≈ 5,500, frontend ≈ 4,500 TS, SQL ≈ 400 |
| Tests | 57 s | backend ~25 s (pg container), frontend ~8 s (Vitest), 5 Playwright e2e ~40 s |

**Deliberately left out:** Redis/Celery (Postgres is the queue), a separate vector database, S3 for blobs (bytea until ~5 GB, behind a `BlobStore` interface), LangChain/LangGraph, Kubernetes, microservices, GraphQL, WebSockets (SSE is enough), billing (the ledger makes it a later add-on), SSO, and Langfuse/Sentry (structured logs + `llm_call` first).
