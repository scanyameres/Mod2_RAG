# Proposal B — Compile the library

## 1. Summary

Stop asking the model to *find* what applies at question time. Pay once per document to **compile** it into data: a document tree (articles, page spans, binding vs commentary), a **scope layer** (which sections apply under which conditions) and **atomic requirements** (parameter, comparator, value/formula, unit, condition), each anchored to an exact quote. Conditions are written over a typed **fact vocabulary** that belongs to a *domain pack* (building, food safety …), discovered by the LLM from the corpus's own scope and definition clauses and approved by the admin. A project is a set of facts; "what applies" is a **pure, deterministic function** `evaluate(facts, kb)` that runs in milliseconds, with three-valued logic (applies / does not / unknown → "ask this fact"). The LLM stays at the edges: compiling, extracting facts from briefs, judging the few conditions too fuzzy to formalise (cached), free questions, writing deliverables. Stack: FastAPI + SQLite (FTS5 + sqlite-vec, Litestream backup to object storage), server-rendered Jinja + HTMX + SSE, PDF.js for highlighted quotes, one container on a €5 VPS/Fly.

## 2. Components and data model

**Entities**
- `Corpus(id, domain, jurisdiction_path ["EU","ES","CAT","Terrassa"], language)`
- `Document(id, corpus, title, edition, valid_from, valid_to, file_hash, status)`
- `Node(id, doc, parent, number, title, kind: normative|commentary|definition|annex, page_from, page_to, text, text_hash)`
- `Fact(id, domain, name, type: enum|number|bool|set|place, unit, values, definition, source_quote, derived_formula?)` — the vocabulary, versioned.
- `Scope(node, condition: Cond, quote: Span, origin: extracted|reviewed)` — the coarse layer, ~20–40 per document.
- `Requirement(id, node, quote: Span, statement, parameter, op, value|formula, unit, condition: Cond, confidence, review: unreviewed|sampled|approved)`
- `Edge(src, dst, kind: refers_to|overrides|develops)` — cross-references and precedence (R10).
- `Topic(domain, name, triggered_by: Cond)` — the "what a project of this kind needs" checklist, for gaps (R3).
- `Project(id, owner, domain, place, facts: {fact: FactValue(value, source: user|brief(Span)|derived, at)})`, `Finding(project, requirement, status, note, judged_by: rule|llm|user)`, `Deliverable`.
- `Cond` is a small JSON AST — `all/any/not`, `cmp(fact, op, value)`, `in`, `has`, `judgement(text, quote)` — never `eval`.

**Key interfaces**
```python
def parse(pdf: bytes) -> ParsedDoc                                   # PyMuPDF: text, spans, fonts, bboxes
def compile_document(doc: ParsedDoc, vocab: Vocabulary, llm: LLM) -> CompiledDoc
def verify(c: CompiledDoc, src: ParsedDoc) -> list[Issue]            # exact quotes, known facts, valid ASTs
def discover_vocabulary(corpus: list[CompiledDoc], llm: LLM) -> VocabularyProposal
def evaluate(facts: Facts, kb: KnowledgeBase) -> Evaluation          # pure, no LLM, < 50 ms
def missing_facts(ev: Evaluation) -> list[FactQuestion]              # ranked by #unknown conditions decided
def extract_facts(text: str, files: list[bytes], vocab, llm) -> list[FactCandidate]
def judge(req: Requirement, facts: Facts, llm) -> Judgement          # cached on (req, relevant-facts hash)
def diff(a: Evaluation, b: Evaluation) -> EvaluationDiff             # R6
def ask(q: str, project: Project, kb, llm) -> AsyncIterator[Event]   # free question, streamed
```

## 3. End to end

**Main job.** (1) User writes a description or attaches a brief → `extract_facts` returns candidate facts, each with the quote it came from; the user confirms. (2) `evaluate` walks the scope layer first: every document and section is *applies* (with the triggering fact), *excluded* (with the exclusion quote) or *unknown*. (3) `missing_facts` turns unknowns into 3–6 questions ("Is the café open to the public? decides 14 sections"). (4) For applicable sections, requirements are evaluated: numeric ones computed exactly (R12: formula + source of each input), `judgement` ones sent to `judge` in parallel and marked "judged", the rest "to check". (5) Topics with no covering node become gaps ("workplace hygiene: not in library"). (6) The result is a checklist the user edits; deliverables are templates filled from facts + findings. Changing a fact re-runs `evaluate` and shows `diff`.

**Free question.** Hybrid search over `Node`s (FTS5 + vectors), restricted to the project's applicable set, query translated to the corpus languages; hits are expanded to the whole article plus its parent scope; the answer must cite node ids and quotes, and `verify` rejects any quote not found verbatim. Streamed over SSE.

## 4. What disappears

- **RC1** gone by construction: applicability is evaluated over *every* scope rule, not sampled; same facts → same list (R2). Completeness becomes a property of the compiled data, which can be measured and reviewed.
- **RC2** gone: structure, binding vs commentary (detected from Dcc typography/colour, confirmed by LLM), editions and scopes are columns, so "dwellings" text is excluded by `use != residential`, not by luck (R8, R9).
- **RC3** gone: the project is facts, not prompt text (R1, R6).
- **RC4** gone: topics × coverage = gaps (R3).
- **RC5/RC6** gone with the stack: server owns state, HTMX swaps fragments, SSE streams, SQLite on a volume with continuous backup (N1, N5).
- **RC7** mostly gone: domain packs + jurisdiction paths derive scope from the project (R14).
- **RC8** gone: nothing to tune.

**Does not disappear:** free Q&A is still retrieval (better, scoped, but probabilistic); `judgement` items are LLM calls (cached, so repeatable, not provable); location → planning zone needs a map/cadastre lookup or the user; table-heavy rules (occupancy densities, U-values by climate zone) need table extraction; legal nuance stays with the professional.

## 5. What gets harder / new risks

- **Wrong compiled data fails silently and consistently.** A mis-extracted condition hides a rule for *every* project. Mitigation: the scope layer is small (≈ 400 rules for the current library) and is **fully reviewed by the admin**; requirements are sampled (20/doc) and carry a visible review badge; a regression suite of gold projects runs on every recompile.
- Ingestion stops being "drop a PDF": it is compile → review → publish. Private user documents (R16) get a "lite compile" (tree + scope only, cents, unreviewed, labelled) and fall back to RAG.
- Vocabulary evolution: renaming/splitting a fact invalidates conditions. Vocabularies are versioned; the compiler re-maps conditions for changed facts only.
- New editions: re-parse, match nodes by number + `text_hash`, recompile only changed nodes; projects pin an edition and show "edition 2025 changes 12 of your requirements".
- More moving parts at ingest (≈ 40 % of the code is the compiler).

## 6. Build order (agent-hours)

0. Experiments in §7 — 5 h.
1. Parser, tree, binding/commentary, PDF viewer with highlighted spans — 8 h.
2. Vocabulary discovery + scope layer + admin review screen — 12 h.
3. `evaluate`, `missing_facts`, fact extraction, project screen, diff — 10 h.
4. Requirement extraction, `verify`, `judge`, calculations — 12 h.
5. Free questions (scoped hybrid search, quote verification, streaming) — 6 h.
6. Deliverables/export, accounts + roles, spending limits, i18n files — 10 h.
7. Deploy, backup, gold-project regression suite, hardening — 7 h.

≈ 70 agent-hours, plus **6–10 human hours** of admin review of the scope layer for the current library. Greenfield; reuse only prompts, templates, translations and the test PDFs. Nothing to migrate.

## 7. Riskiest assumptions and experiments

1. **Scope clauses formalise well.** Hand-label 40 scope clauses (DB SI, DB HR, Codi d'Accessibilitat, POUM zone chapter); run extraction with two models. Pass: ≥ 95 % quotes match verbatim, ≥ 85 % conditions correct, ≤ 15 % fall back to `judgement`.
2. **The vocabulary converges.** Run discovery document by document over all 16; plot new facts per added document. Pass: ≤ 120 facts total and < 5 new facts per document after the 8th. If it keeps growing, the design degrades into per-document ad-hoc facts.
3. **The scope layer alone delivers completeness.** Gold lists for 5 briefs (the sample office, housing block, warehouse, school, refurbishment of an existing bar). Pass: ≥ 95 % document recall and ≥ 85 % section recall with ≤ 20 % "unknown → ask" after the fact questions. (Side check, 1 h: Dcc commentary separable by PyMuPDF font/colour spans on 10 pages.)

## 8. Expected numbers

| Metric | Today | Target |
|---|---|---|
| Applicable documents found (sample brief) | 45–55 %, varies per run | ≥ 95 % (11/11), identical every run |
| Applicable sections found | not measurable | ≥ 85 %, each with its reason |
| Latency to first output | 2.8–7.3 s | < 0.3 s for the evaluation once facts exist; fact extraction streams in 3–8 s |
| Compile current library (≈ 1.2 M source tokens; 3 passes + verify ≈ 5 M in, 1.5 M out) | — | ≈ $15–25 with a cheap model for requirements and a strong one for the scope layer; ≤ $80 all-strong; per edition change: cost of changed nodes only |
| Cost per project analysis | $0.002–0.005 per question, incomplete | ≈ $0.05–0.20 (facts + ~30 judgements + deliverable), then $0.003 per free question |
| Hosting | free, loses data | €5–7/month VPS or Fly + free object storage backup |
| Lines of code | 4,600 app + tests | ≈ 5,500 app (compiler 2,000, evaluator 400, API 1,200, templates 1,500, rest 400) + 2,500 tests |
