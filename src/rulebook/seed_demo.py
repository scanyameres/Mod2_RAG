"""The demo project: an invented office building in Terrassa, "already started".

    uv run python -m rulebook.seed_demo --generate

runs the real fact extraction, triage and gaps once against the real library (paid, about
$0.05; needs OPENROUTER_API_KEY and data/library.db) and writes the result to
samples/demo_project.json. The work is done in a temporary app database, so data/app.db is not
touched. Two decisive facts (evacuation height, POUM zone) are left missing before the triage,
so the demo looks like a dossier in progress, as in the mockup. Reasons, facts and gaps are
written in English and translated into the other interface languages in one call each, so
every language shows the same decisions.

    uv run python -m rulebook.seed_demo --checks

adds the invented technical description (samples/memoria_office_terrassa.pdf) to the snapshot
and runs the automatic compliance check of CHECK_DOCUMENTS once per interface language (paid,
about $0.05 per document and language), so the demo shows findings at no cost to visitors.

Visitors get a copy of the snapshot at no cost with dossier.load_demo() ("Open the demo project").
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from datetime import date
from pathlib import Path

from rulebook import db, dossier, i18n, library, runs, settings

SOURCE_PDF = settings.PROJECT_ROOT / "samples" / "project_office_terrassa.pdf"
JURISDICTION = "es/ct/terrassa"
NAME = {"en": "Office building, Terrassa", "ca": "Edifici d'oficines, Terrassa", "de": "Bürogebäude, Terrassa"}
BRIEF = {
    "en": "New office building in Terrassa: ground floor + 4, basement car park, café open to the public. Invented example.",
    "ca": "Edifici d'oficines de nova planta a Terrassa: planta baixa + 4, aparcament soterrani, cafeteria oberta al públic. Exemple inventat.",
    "de": "Neubau eines Bürogebäudes in Terrassa: Erdgeschoss + 4, Tiefgarage, öffentliches Café. Erfundenes Beispiel.",
}
LEFT_MISSING = ("evacuation_height_m", "poum_zone")  # So the demo looks in progress.
TECHNICAL_PDF = settings.PROJECT_ROOT / "samples" / "memoria_office_terrassa.pdf"
CHECK_DOCUMENTS = ("cte/Dcc Seguridad de Utilización y Accesibilidad.pdf", "cte/Dcc Seguridad en caso de Incendio.pdf")

TRANSLATE_PROMPT = """Translate the values of this JSON object from English into {language}. They are short texts of a building-regulations app for architects (facts of a project, reasons why a regulation applies, topics of regulations). Keep numbers, units, names of regulations and anything in quotation marks unchanged. Reply with JSON only, the same keys: {{"texts": {{...}}}}

{texts}"""


def _translate(texts: dict[str, str], lang: str, project_id: int, run) -> dict[str, str]:
    prompt = TRANSLATE_PROMPT.format(language=i18n.language_name(lang), texts=json.dumps({"texts": texts}, ensure_ascii=False))
    data = dossier._call(prompt, project_id, run, max_tokens=8000)
    result = data.get("texts") or {}
    return {k: str(result.get(k) or v) for k, v in texts.items()}


def generate(out: Path = dossier.DEMO_FILE) -> dict:
    """Run the real analysis once in a temporary app database and write the snapshot. Returns a summary."""
    if not library.documents():
        raise SystemExit("The library is empty: build data/library.db first.")
    tmp = Path(tempfile.mkdtemp(prefix="rulebook-demo-"))
    db.configure(app_path=tmp / "app.db")
    started = time.perf_counter()
    project_id = dossier.create_project(None, "demo", NAME["en"], BRIEF["en"], JURISDICTION,
                                        [(SOURCE_PDF.name, SOURCE_PDF.read_bytes())])
    snapshot: dict = {}

    def work(run):
        run.emit("status", text="facts")
        dossier.extract_facts(project_id, "en", run)
        with db.app() as con:
            con.executemany("UPDATE facts SET value='', quote='', confirmed=0 WHERE project_id=? AND key=?",
                            [(project_id, k) for k in LEFT_MISSING])
        dossier.triage(project_id, "en", run)
        dossier.find_gaps(project_id, "en", run)
        facts, decided, gaps = dossier.facts(project_id), dossier.decisions(project_id), dossier.gaps(project_id)
        texts = {f"f:{k}": f["value"] for k, f in facts.items() if f["value"] and not f["value"].replace(".", "").isdigit()}
        texts |= {f"d:{doc}": d["reason"] for doc, d in decided.items() if d["reason"]}
        texts |= {f"g:{i}": g["topic"] for i, g in enumerate(gaps)}
        translated = {"en": texts} | {lang: _translate(texts, lang, project_id, run)
                                      for lang in settings.LANGUAGES if lang != "en"}
        pick = lambda key, plain: {lang: translated[lang][key] for lang in translated} if key in texts else plain  # noqa: E731
        snapshot.update({
            "generated": date.today().isoformat(),
            "model": settings.DOSSIER_MODEL,
            "project": {"name": NAME, "brief": BRIEF, "jurisdiction": JURISDICTION,
                        "files": [{"file_name": f["file_name"], "text": f["text"]} for f in dossier.project_files(project_id)]},
            "facts": [{"key": k, "value": pick(f"f:{k}", f["value"]), "source": f["source"], "quote": f["quote"],
                       "confirmed": f["confirmed"]} for k, f in facts.items()],
            "decisions": [],
            "gaps": [{"topic": pick(f"g:{i}", g["topic"]), "regulation": g["regulation"]} for i, g in enumerate(gaps)],
        })
        for doc, d in sorted(decided.items()):
            nodes = {n["id"]: n for n in library.outline(doc, settings.TRIAGE_OUTLINE_DEPTH)}
            snapshot["decisions"].append({
                "document_id": doc, "verdict": d["verdict"], "reason": pick(f"d:{doc}", d["reason"]), "quote": d["quote"],
                "facts_used": d["facts_used"],
                "sections": [{"id": s, "title": nodes[s]["title"], "page_start": nodes[s]["page_start"]}
                             for s in d["sections"] if s in nodes]})

    run_id = runs.start("analyse", work, session_id="demo", project_id=project_id, wait=True)
    if runs.get(run_id)["status"] != "done":
        raise SystemExit(f"The analysis failed: {runs.get(run_id)['error']}")
    with db.app() as con:
        cost = con.execute("SELECT SUM(cost) FROM ledger WHERE run_id=?", (run_id,)).fetchone()[0] or 0.0
    snapshot["cost_usd"] = round(cost, 5)
    out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {v: sum(1 for d in snapshot["decisions"] if d["verdict"] == v) for v in dossier.VERDICTS}
    return {"seconds": round(time.perf_counter() - started, 1), "cost_usd": cost, "verdicts": counts,
            "sections": sum(len(d["sections"]) for d in snapshot["decisions"]), "gaps": len(snapshot["gaps"]),
            "file": str(out)}


def generate_checks(out: Path = dossier.DEMO_FILE, documents: tuple[str, ...] = CHECK_DOCUMENTS) -> dict:
    """Add the technical description to the snapshot and store the check of `documents` in every
    language (each language is a separate run: requirements and explanations are written in it)."""
    snapshot = json.loads(out.read_text(encoding="utf-8"))
    files = [f for f in snapshot["project"].get("files", []) if f["file_name"] != TECHNICAL_PDF.name]
    files.append({"file_name": TECHNICAL_PDF.name, "text": dossier.file_text(TECHNICAL_PDF.name, TECHNICAL_PDF.read_bytes())})
    snapshot["project"]["files"] = files
    out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    db.configure(app_path=Path(tempfile.mkdtemp(prefix="rulebook-demo-")) / "app.db")
    results: dict[tuple[str, str], dict] = {}
    cost = 0.0
    for lang in settings.LANGUAGES:
        project_id = dossier.load_demo(None, f"demo-{lang}", lang)
        for document_id in documents:
            run_id = dossier.start_check(project_id, document_id, lang, None, f"demo-{lang}", wait=True)
            if runs.get(run_id)["status"] != "done":
                raise SystemExit(f"The check failed: {runs.get(run_id)['error']}")
            titles = {n["id"]: n["title"] for n in library.outline(document_id, settings.TRIAGE_OUTLINE_DEPTH)}
            for (doc, node_id), c in dossier.checks(project_id).items():
                if doc == document_id:
                    entry = results.setdefault((doc, titles[node_id]), {})
                    entry[lang] = {"suggestion": c["suggestion"], "requirements": c["requirements"]}
            with db.app() as con:
                cost += con.execute("SELECT SUM(cost) FROM ledger WHERE run_id=?", (run_id,)).fetchone()[0] or 0.0
    snapshot["checks"] = [{"document_id": doc, "section": section, "result": by_lang}
                          for (doc, section), by_lang in sorted(results.items())]
    snapshot["checks_cost_usd"] = round(cost, 5)
    out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"sections": len(results), "cost_usd": round(cost, 5)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--generate", action="store_true", help="run the paid analysis and write samples/demo_project.json")
    parser.add_argument("--checks", action="store_true", help="run the paid compliance check of the demo documents")
    args = parser.parse_args()
    if not (args.generate or args.checks):
        parser.print_help()
        return
    if args.generate:
        print(json.dumps(generate(), indent=1))
    if args.checks:
        print(json.dumps(generate_checks(), indent=1))


if __name__ == "__main__":
    main()
