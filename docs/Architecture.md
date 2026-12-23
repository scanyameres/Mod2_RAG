# Architecture

Rulebook helps people find the regulations that apply to a building project and ask about them. Every statement it makes is traced to the exact words on a page. Two ideas carry the design:

- A project has a **dossier**: its decisive facts, what applies and why, what the library lacks, and the user's review of each section. The dossier is the context of every answer about that project.
- Long work runs on the server as **runs** whose events the browser follows. A page reload or a lost connection loses nothing.

The reasons for this design (measurements, the alternatives considered, a red-team review) are in [rethink/](rethink/); the mockups are in [mockups/index.html](mockups/index.html); the interfaces between the areas are in [contracts.md](contracts.md).

## Components

| Area | Modules | What it does |
|---|---|---|
| Foundation | `settings`, `config`, `db`, `llm`, `costs`, `runs`, `i18n`, `app_settings`, `users`, `backup`, `housekeeping` | Constants and secrets. `db` opens the two SQLite databases. `llm` talks to OpenRouter (OpenAI-compatible, streaming, tool calls) and has a `FakeLLM` for tests. `costs` keeps the cost ledger and the spending limit. `runs` holds background work and its append-only event log. `i18n` serves the EN/CA/DE texts. The rest covers admin settings, bcrypt accounts and the GitHub backup of app.db. |
| Library | `ingest`, `library`, `build_library` | `ingest`: each PDF becomes a tree of sections (from the PDF bookmarks when they describe the document, else detected from headings) and passages. Two-column pages are read column by column. Passages never span two pages or sections, and each is marked binding or commentary by font size. `library`: keyword search (SQLite FTS5, bm25) and optional meaning search (embeddings), merged by Reciprocal Rank Fusion. It also gives outlines, section texts, a document's own scope article, and page images with the passage highlighted. |
| Ask | `agent`, `prompts`, `guard`, `calculator`, `templates`, `diagrams`, `flow`, `conversations`, `export` | `agent` is an explicit tool loop, without a framework: search the library, read passages or a whole section, calculate, write a document from a template, draw a decision diagram. The guard checks the question in parallel with the first model call. Steps, sources, work products and costs are stored per conversation. Export goes to MD, CSV, JSON and PDF. |
| Dossier | `dossier`, `dossier_report`, `seed_demo` | Steps 1–5 below. `seed_demo` loads a demo project at no cost. |
| Web | `web/app.py` + `routes_ask`, `routes_dossier`, `routes_library`, `routes_admin` | FastAPI pages rendered with Jinja2. htmx handles partial updates; Server-Sent Events (`/runs/{id}/events`, resumable) carry run progress. Pages only draw. |

### The dossier

1. **Facts.** The model extracts the decisive facts from the brief and files. A fact counts as confirmed only when its quote appears word for word in the source; otherwise it stays unconfirmed until the user confirms it. Missing facts are shown as questions.
2. **Triage.** There is one model call per document of the project's jurisdiction, all in parallel. Each call sees the document's outline and its own scope text, plus the confirmed facts.
   - **Rule enforced in code:** "not applicable" needs a quote found in the document's scope text. Without one it becomes "to check", so an exclusion is never silent.
   - The sections chosen vary between runs, so they are shown as a reading list, not as verdicts.
3. **Gaps.** One call lists the rules the project needs that the library lacks.
4. **What changed.** Editing a fact re-runs the triage, with each document's previous decision as an anchor, and stores the difference.
5. **Review (the user's work, no model).** The dossier page is built around it: three steps (facts → what applies → your review) and one card per regulation. Each section of the reading list is marked "complies", "needs action" or "not relevant", with a note (`dossier.set_review`, table `reviews`); the rest of a document can be marked at once. A document "to check" gets the user's decision (applies / does not apply), which overrides the model's verdict on the page, in the report and in Ask's search. Progress is counted per document and overall; reviews survive a new analysis. Ask's context carries the sections that need action and the notes.
6. **Automatic check (one model call per section, paid, on request).** For one regulation at a time, `dossier.check_document` reads each listed section (its own text, without the subsections listed separately) next to the project's uploaded documents, and asks which requirements the project meets, misses, or gives no data for. Code keeps a requirement only if its quote is found word for word in the section, and turns "complies" / "does not comply" into "data missing" when the quote from the project's documents is not found. The result is a *suggestion* per section (table `checks`), shown next to the user's marks; "Accept" turns it into a mark, but the check never marks anything itself. The page shows the estimated cost first (about $0.06–0.10 per regulation), the spending limit stops it between sections, and a check is flagged as out of date when the project's documents change. One check per project runs at a time.
7. **Report.** Printable, with Markdown and PDF export; it includes the review, its notes and the requirements the check found unmet.

## Data

- `library/<corpus>/*.pdf` holds the documents. `corpora.toml` defines the corpora with their jurisdiction path (`es`, `es/ct`, `es/ct/terrassa`). A project in a place uses every corpus on that path.
- `data/library.db` is derived from `library/` by `build_library`, and committed so a deploy answers at once. Embeddings are optional and paid (about $0.04 for today's library). Without them, search is keyword-only and the library page says so.
- `data/app.db` holds accounts, projects, conversations, runs and the cost ledger. It is git-ignored. When `BACKUP_REPO` and `GITHUB_TOKEN` are set, it is copied (gzipped) to a private repository a minute after any change (`db` reports every write) and at shutdown, and restored from there when a fresh server starts. It also keeps the cookie key when `SESSION_SECRET` is not set, so logins survive restarts. The cookie carries the account's session version, raised on logout and on a new password, so copies of an older cookie stop working.
- Passage and section ids are never reused (`AUTOINCREMENT`): a citation stored in a conversation either opens its own passage or, after a rebuild, "not found", never other text.
- `housekeeping` deletes, daily, the events of runs finished two days ago and the anonymous work nobody can reach any more (its cookie has expired). The cost ledger is kept.

## Runs

At most one answer per conversation, one analysis and one check per project, and one library job (parsing or embedding) run at a time. Unique indexes on `runs` enforce this atomically, and `runs.start` raises `Busy`. A failure is sent as a `failed` event with a code (no key, timeout, rate limit, provider, restart), which the page shows translated; the details go to the server log. The browser's own `error` event (a dropped connection) is only a reconnect. A run's events can be read and cancelled only by the visitor who started it.

## Deployment

`Dockerfile` plus `render.yaml` describe a free Render web service. That plan sleeps after 15 minutes idle and its disk is wiped on restart, so the backup variables are needed there. The same image runs on Fly.io with a small volume, at a few dollars a month. It runs as one process, because runs live in its threads.

## Major decisions

- **No Streamlit, no LangChain.** Server-rendered pages with htmx, and runs that live on the server, make streaming, reloads and multi-step work simple. The whole tool loop is one readable module (`agent.py`).
- **SQLite only.** One file for the library (FTS5 plus float16 vectors searched with numpy) and one for people's work. It is enough for thousands of documents and costs nothing to host.
- **Per-document triage over outlines.** In experiments, asking about the whole library at once missed most documents. One call per document found every applicable document, with no false positives, for about $0.02 per project.
- **Commentary is labelled, never dropped.** The CTE "documentos con comentarios" mix the binding text with ministry commentary. The commentary is useful, but the answers say which kind they quote.
- **Every paid call goes through `costs.record`**, so each person's spending limit is exact and the admin sees costs per model.
- **The check suggests, the user decides.** A model reading a short project description mostly finds missing data, and sometimes misreads a figure; quotes checked in code make each claim verifiable, and only the user's mark counts as reviewed.
- **Interface in English, Catalan and German.** A test checks that every language has every text.
