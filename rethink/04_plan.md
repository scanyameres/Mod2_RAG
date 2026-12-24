# 4. Plan

## The recommended design in one paragraph

**Ask, grounded in a project dossier.** A project holds the facts the professional confirmed. The library holds documents as trees: sections with page spans, binding text kept apart from commentary, scope clauses, and the jurisdiction and edition of each document. An analysis triages every section in scope and records each decision with its reason. Excluding a section needs a quote from the document; anything uncertain is shown as "to check". Questions start from the sections that apply, read them whole, and cite the exact words on the page. Long work runs as server-side runs that the browser follows; the browser never holds the state. The stack is one Python process (FastAPI, Jinja + HTMX + SSE, PDF.js), one SQLite file with FTS5, and a provider interface of about 100 lines over OpenRouter, without LangChain. It runs on a managed host for about $5/month with nightly backups.

## Measured targets

| | Today (measured) | Target | Evidence so far |
|---|---|---|---|
| Applicable documents found for a project | 45–55 %, differs per run | ≥ 95 % on an independent gold set, same result on every run | Invented office brief: 11/11 in 3/3 runs (E1b). One-sentence Catalan brief (café, change of use): 8/8 in 5 of 6 single runs, 8/8 with a majority of 3 in both trials (E4); both trials also included SE and SE-AE, which is defensible for a change of use |
| Sections whose decision changes between identical runs | n/a | ≤ 2 % shown as decided; the rest shown as "to check" | **Not reached yet.** 17–23 % with a single run; **a majority of 3 did not help** (0.77 Jaccard between two majority sets, E4). The fix must be structural: quoted exclusions, scope clauses in the prompt, a level-by-level walk, and stored decisions. Measured in step 0 |
| Gaps in the library shown | never | every analysis | 11 concrete gaps for $0.03 (E1c) |
| Cost of a project analysis | n/a | ≤ $0.10 | $0.016 per pass with Haiku (E1b) |
| First visible output after asking | 2.8–7.3 s | < 0.3 s (status), first words < 2 s | — (spike in step 1) |
| Work lost on reload or restart | the answer in progress | none | — (spike in step 1) |
| Cold start | 28 s | < 3 s | 15.8 s of it is imports; LangChain is removed |
| Controls on the first screen | 52 | ≈ 10 | mockup |
| Hosting | $0, loses accounts and uploads | ≈ $5/month, nothing lost | — |
| Code | 4,600 lines | ≈ 3,500 lines | estimate |

## Order of work

Each step is useful even if the next one is never built.

0. **Validate (≈ 4 h, no app code).** Turn the experiment scripts into a generator that writes a static HTML dossier: facts, what applies with reasons, exclusions with quotes, gaps. Run it on 2–3 real projects from friends. Have one architect label the gold set. *Stop and decide here.*
1. **Library v2 (≈ 10 h).** PyMuPDF parsing, trees (bookmarks, else model-proposed headings verified on their page), binding/commentary by layout, scope clauses, FTS5, admin ingest with the cost shown first. Re-ingest the 16 PDFs (≈ $3).
2. **Runs and the provider (≈ 6 h).** Run and event tables, an in-process worker, SSE with resume, the `llm/` interface and `FakeModel`, the cost ledger. Includes the latency/reload spike.
3. **Dossier (≈ 10 h).** Fact extraction and confirmation, derived facts, triage with quoted exclusions (voting only if step 0 shows it helps), gaps, diffs when a fact changes.
4. **Ask (≈ 6 h).** Scoped navigation (`map` / `open` / `find`), streamed answers, citations that open the highlighted page.
5. **Product shell (≈ 10 h).** Accounts by admin invite, roles, spending limits, EN/ES/CA UI, project list, report skeleton, Markdown and print export, deploy and backups.
6. **Phase 2, after real use:** requirement extraction and checks, private documents, DOCX/PDF export, precedence links, a second domain or jurisdiction.

Total for steps 1–5: about 45 agent-hours, plus 4 for step 0.

## How data and users move over

There is nothing to migrate: the user confirmed that all history is demo data. The 16 PDFs in `data/library/` are re-ingested into the new library; the LanceDB index is discarded. The admin creates the accounts again (admin vs user role kept). `categories.toml` becomes corpus metadata, and `templates.toml` carries over as the report templates. The old app stays runnable until the new one is deployed, then it is archived on a branch.

## Risks

- **Triage quality on real, terse briefs and on scope hidden in tables or annexes.** Mitigated by the quoted-exclusion rule, "to check" as the default, and the gold set. This is *the* risk; step 0 measures it before anything is built.
- **Trees for the 7 PDFs without bookmarks** (all SE documents, HE, POUM). The model proposes headings; code verifies each one on its page.
- **Liability.** A professional may trust "not applicable". Every exclusion carries a quote, every export a disclaimer and a "verified by / date" field.
- **Privacy.** Project briefs go to US model providers. Use zero-data-retention routing now; the EU/local options of `PRIVACY_OPTIONS.md` are a configuration change behind the provider interface.
- **Solo maintenance.** One language (Python), one process, one database file, no framework magic.

## Questions only you can answer

1. **Step 0:** can you get 2–3 real (anonymised) project briefs from friends, and one architect to label what applies? This decides whether we build.
2. **Who is the first user:** architects in Catalonia only for now (one pack, ES/CA UI), or do you want a second domain early to prove the generalisation?
3. **Hosting:** is about $5/month on a managed host acceptable, or must it stay free? Free means keeping Streamlit Cloud's limits, or using a free Postgres that sleeps when idle.
4. **Privacy:** may project briefs go to US model providers with zero data retention, or must version 1 already use an EU provider?
5. **Rewrite vs evolve:** I recommend a fresh codebase next to the old one (the logic modules are reused where they fit). Do you agree, or do you prefer to evolve the current repository step by step?
