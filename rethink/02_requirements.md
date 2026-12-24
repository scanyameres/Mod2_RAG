# 2. What must be true

Written domain-neutral on purpose: the product should serve any professional whose project must meet a body of strict rules (building codes today; later e.g. medical devices, food safety, machinery, electrical installations). Building examples in brackets.

Words used: **library** = the rule documents; **corpus** = one coherent set of them (e.g. "Spain – building", "Catalonia – building", "Terrassa – planning"); **project** = what the professional is working on; **requirement** = one obligation in a document, with the conditions under which it applies.

## Requirements (what people need to do, and why)

### Projects
- **R1 Describe the project once.** A professional states the project in their own words and/or attaches files; the system turns that into project *facts* (use, size, height, occupancy, location, new/existing …), shows them, and asks only for the missing facts that change which rules apply. *Why:* the facts decide everything else; re-explaining per chat is waste and error.
- **R2 See everything that applies — and what does not, and why.** For a project, a complete and repeatable list of applicable documents and sections, each with the reason it applies (the fact that triggers it) or does not (scope exclusion). Same project facts → same list. *Why:* this is the main job; a missed rule is the costly failure (RC1).
- **R3 Know the gaps.** The system says which topics a project of this kind needs but the library does not cover [workplace toilets → RD 486/1997 not in library]. *Why:* silence looks like "no rule".
- **R4 Get the concrete requirements.** For each applicable section: the requirement, its value, evaluated against the project facts where possible (computed exactly), and a status: complies / does not comply / to check / not applicable. *Why:* turns a reading list into work done.
- **R5 Ask anything, in context.** Free questions in any language, answered from the library in the user's language, with the project facts known. *Why:* the long tail of real questions.
- **R6 Follow changes.** When a fact changes [height 14 m → 16 m], see which requirements and statuses change. *Why:* projects evolve; rechecking everything by hand is what professionals fear.
- **R7 Produce deliverables.** Reports, letters, checklists, decision diagrams from templates, filled from the project and its findings, editable, exported as PDF/DOCX/Markdown. *Why:* the output a client or authority receives.

### Trust
- **R8 Every statement traceable to the exact words.** Document, edition, section, page, and the quoted span highlighted in the original; one click to see it. *Why:* professionals sign off; they must verify.
- **R9 Binding vs guidance is visible.** Normative text, official commentary and recommendations are told apart. *Why:* commentary is not law (the Dcc PDFs mix both).
- **R10 Precedence and conflicts are flagged.** When a municipal rule overrides a national one, or two rules disagree, the system says so. *Why:* the hardest part of the job.
- **R11 Answers only from the library; no legal advice.** Refuses to invent; says "not in the library" plainly. Robust to prompt injection in questions, project files and documents.
- **R12 Exact, auditable calculations.** Every computed value shows formula and the source of each input.

### Library
- **R13 Curate corpora.** An admin adds, replaces and retires documents; tags jurisdiction, domain, document kind (binding / guidance) and edition/validity; sees the cost before ingesting; changes persist. *Why:* the library is the product's value.
- **R14 Scope follows the project.** The corpora searched are derived from the project's location and domain (hierarchy: municipality ⊂ region ⊂ country ⊂ EU), not chosen with toggles; the user can see and override. *Why:* growth beyond Terrassa/Spain/architecture (RC7).
- **R15 Browse the library.** Anyone sees what the library holds and opens any document at any page.
- **R16 Private documents.** A user (later: an organisation) may add their own documents [client brief, internal standards] that only they can use.

### Accounts, cost, languages
- **R17 Accounts and roles.** Users and one or more admins; a user's projects persist and are private to them (later: shared within a team).
- **R18 Cost control.** Per-user spending limit set by the admin; each user sees what they spent.
- **R19 Interface languages.** EN, CA, DE today; adding a language is adding a file.
- **R20 Export.** A project (facts, findings, conversation, deliverables) can be exported in a readable and a machine-readable form.

### Non-functional
- **N1 Hosting** free or ≤ $20/month to start; must not lose data on restart.
- **N2 Python backend** (the maintainer's language). Frontend may be anything.
- **N3 Tests run offline**, with fake models, no API key.
- **N4 Model provider is swappable** (OpenRouter today; an EU provider or local models later, see `PRIVACY_OPTIONS.md`).
- **N5 Responsiveness:** first visible output < 1 s after asking; nothing ever blocks the UI; reloading never loses work.

## Contracts (what other things depend on)

Since no data needs migrating, only these are real external contracts:

| Contract | Who depends on it | Keep? |
|---|---|---|
| OpenRouter API: chat completions with tool calling and structured output, embeddings, `/models` prices, reported cost per request | the app | Yes, behind one provider interface (N4) |
| Library file formats: PDF (text-based), TXT, MD | the admin's documents | Yes; add DOCX/HTML later |
| Project input formats: PDF, TXT, MD | users | Yes |
| Document templates as a plain text file the admin edits (`templates.toml`) | admin | Yes (format may change) |
| Corpus/category definitions in a plain text file (`categories.toml`) | admin, git | Replace by corpus metadata in the library (R13) |
| Secrets: `OPENROUTER_API_KEY`, `AUTH_COOKIE_KEY`, `HISTORY_REPO`, `GITHUB_TOKEN` | hosting | Key stays; the rest depend on the chosen design |
| Exports: Markdown, JSON, PDF; Mermaid text for diagrams | users, other tools (mermaid.live, draw.io, Notion) | Yes; CSV optional |
| Accounts in `config.yaml` (bcrypt), admin role | admin | Concept yes (admin vs user); storage free to change |
| Deploy: Streamlit Community Cloud, Python 3.14, `uv.lock` | hosting | Free to change (N1) |
| LanceDB index in `data/index/`, history JSON in `data/users/` | only the app | Internal: free to change |

## Features that cost far more than they give — recommendation (you decide)

| Feature | Cost today | Recommendation |
|---|---|---|
| Flow diagram (You → Guard → Model …, pulsing steps, afterglow, help boxes) | `flow_diagram.py` 215 lines, CSS, event-to-stage inference, redraw per event | **Drop.** Replace with a one-line live status in the answer ("Reading SI 3 Evacuation…"). |
| Search-steps view (match bars, ranks, raw scores per passage) | ~150 lines, a full Output tab, stored per answer (most of the 37 KB/question) | **Drop** for users; keep a debug trace for the admin. |
| Per-chat knobs: passages per search, searches per answer, hybrid on/off | sliders, settings stored per message, explained in help texts | **Drop.** Fixed by design (RC8). |
| Model picker for users | price estimates per model, select box | **Admin setting only.** |
| Category toggles | sidebar, colours per type, prompt text for active/inactive types | **Replace** by automatic scope from the project (R14), with an override. |
| Colour-coding system linking controls to flow steps | CSS per container key, shades per category | **Drop** with the flow diagram. |
| In-app account creation | lost on restart today, no password rules | **Drop** for now: admin invites users. |
| GitHub repository as history backup | a commit per answer, a token, a second repo | **Drop**: a real database (N1). |
| CSV export of the conversation | a format nobody needs for a chat | **Drop**; keep Markdown/JSON/PDF. |
| Resizable output column (custom JS + localStorage) | custom script | **Drop** unless the new layout needs it. |
| Separate guard model call before every question | one extra serial request (≈ 1–3 s before anything happens) | **Keep the protection, change the mechanism**: run in parallel with the first step, or fold into the main call's structured output (decide in stage 3). |
