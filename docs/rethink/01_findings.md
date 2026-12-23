# 1. What we have: measurements and root causes

Measured on 2026-12-23 against the current app (commit 2317d75), the real library (16 PDFs, 2,120 pages, 8,540 chunks, 889,500 words) and the real API (Claude Haiku 5.5, the default model). Raw output: the benchmark script ran each question through `agent.answer_question()` exactly as the page does.

## Measurements

| What | Measured |
|---|---|
| Answer time (6 questions) | 8.2 – 22.0 s, median ≈ 15.7 s |
| First visible sign of progress | 2.8 – 7.3 s (guard + first model round); the answer text arrives all at once, not streamed |
| Cost per answer | $0.002 – $0.005 (16k – 46k input tokens) |
| One search alone | 0.7 – 0.8 s (mostly the embedding round trip) |
| Cold start | Python imports 15.8 s; first page drawn 28 s after the server started; warm reload 3.8 s |
| First screen | 37 buttons + 15 inputs before the user has asked anything; 8 controls expose retrieval internals (types, hybrid, passages, searches, model …) |
| History | ≈ 37 KB stored per question; the whole user file is rewritten and uploaded (one GitHub commit) after every answer |
| Code | 4,600 lines of app code; `page_chat.py` alone 1,215; roughly half of the 40 recorded design decisions are workarounds for Streamlit (locking, reruns, CSS, cookie waits, iframes, no page links) |
| Tests | 331 pass in 57 s, offline |

Speed and cost are not the problem: answers are cheap and acceptably fast. **The quality of the main job is.**

## The main job, measured: "Which regulations apply to my project?"

The sample brief (`sample_data/project_office_terrassa.pdf`: office building, ground + 4 floors, basement car park, public café, 4,000 m², 300 people, Terrassa) was asked twice with the same words.

Documents of the library that apply to this project (my judgement, 11 of 16): DB SE, SE-AE, SE-C, DB SI, DB SUA, DB HE, DB HR, DB HS, RITE, Codi d'Accessibilitat, POUM Terrassa. Not applicable: SE-A, SE-M, SE-F (structure is concrete; marginal), RSCIEI (industrial), Decret d'Habitabilitat (dwellings).

| | Run 1 | Run 2 |
|---|---|---|
| Documents cited | 6 of 11 (55 %) | 5 of 11 (45 %) |
| Missing | HR (acoustics, **explicitly asked for in the brief**), HS, structure ×3, … | the same + SUA |
| Passages seen | 24 of 8,540 chunks (0.3 %) | 24 |
| The model's own verdict | "I searched four times, so the list below is incomplete." | "Several topics are still open" |

Typical wrong material in the answer: a turning circle for *dwellings*, terrace rules for *existing bars*, heights from one specific sector plan (Pla de Les Fonts) presented with a caveat. The plot's POUM zone was never determined, so no height or setback was given.

Other questions: "office toilets per floor" → correctly says the library does not contain the rule (it is in workplace regulations, RD 486/1997, not in the library) — but the user learns about the gap only by asking. "Stair width" → a good answer with a calculation. "Ramp slope" → good. **Narrow questions work; the project-level job does not.**

Also observed: the first project run wrote its search queries in English against Spanish/Catalan documents (BM25 cannot match across languages); the Dcc PDFs are *commented editions* (binding text mixed with the ministry's commentary) and the app does not tell the two apart; 7 of 16 PDFs have no bookmarks and the heuristic heading detection found 11 sections in RITE and 4 in RSCIEI.

## Root causes: the design decision behind each big problem

| # | Problem | Design decision that causes it |
|---|---|---|
| RC1 | Project-level answers are incomplete (≈ 50 % of applicable documents) and differ between runs | **Applicability is discovered by budgeted search at question time** (≤ 4 searches × 6 passages = 0.3 % of the corpus). Completeness is impossible by construction: the model samples, it never sees the map. |
| RC2 | Wrong-context passages (dwellings, existing buildings, one sector plan), no binding/commentary distinction, weak section info | **The corpus is a bag of 1,000-character chunks; its structure is thrown away.** Scope clauses ("applies to …"), hierarchy, document type, edition and jurisdiction are not data, so nothing can filter on them. |
| RC3 | The project is re-explained per chat; nothing is tracked; the work product is one markdown blob rewritten in full | **The chat is the unit of work; the project is a text blob in the prompt.** Facts that decide applicability (use, area, height, occupancy, zone) are not structured, so they cannot drive filtering, cannot be checked for gaps, and cannot be reused. |
| RC4 | Gaps in the library are found by accident | Same as RC1/RC2: with no map of "what a project of this kind needs", there is nothing to compare the library against. |
| RC5 | UI locks while answering, 1,215-line page, CSS hacks, no streaming, no deep links to a PDF page, lost answers on reload | **Streamlit's rerun-the-whole-script model** for an app with long-running, stateful, streaming interactions. |
| RC6 | Accounts and uploads vanish on restart, a commit per answer, cannot grow past one corpus | **Git/GitHub as the database on an ephemeral host.** |
| RC7 | Cannot extend beyond Terrassa / Spain / architecture | **One global corpus with flat category folders**: no jurisdiction hierarchy, no domain packs, no private per-user documents, no editions. Scope is chosen by the user with toggles instead of derived from the project. |
| RC8 | Users tune search internals | **Retrieval weaknesses are exposed as knobs** (passages, searches, hybrid, model) instead of being solved. |
