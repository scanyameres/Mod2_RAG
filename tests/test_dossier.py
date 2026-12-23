"""The dossier: facts, triage with the quoted-exclusion rule, gaps, re-triage diffs, context, demo, pages.

The library is replaced by a small fake (monkeypatched), and the model by the FakeLLM, whose
script answers each prompt by what it asks for.
"""

import json

import pytest
from fastapi.testclient import TestClient

from rulebook import dossier, dossier_report, library, runs, users

DOCS = {
    "cte/SI.pdf": {"title": "DB SI Seguridad en caso de incendio", "corpus_id": "cte",
                   "scope": "Este DB se aplica a los edificios de cualquier uso, excepto los industriales.",
                   "outline": [(11, 1, "SI 1 Propagación interior", 5), (12, 1, "SI 3 Evacuación de ocupantes", 20),
                               (13, 2, "SI 3.5 Protección de escaleras", 24), (14, 1, "SI 5 Intervención de bomberos", 40)]},
    "cte/RSCIEI.pdf": {"title": "RSCIEI Establecimientos industriales", "corpus_id": "cte",
                       "scope": "Este reglamento se aplica a los establecimientos industriales de nueva construcción.",
                       "outline": [(21, 1, "Ámbito de aplicación", 1)]},
    "cte/SE-A.pdf": {"title": "DB SE-A Acero", "corpus_id": "cte", "scope": "Estructuras de acero en edificación.",
                     "outline": [(31, 1, "Generalidades", 1)]},
    "poum_terrassa/POUM.pdf": {"title": "POUM Terrassa", "corpus_id": "poum_terrassa", "scope": "Normes del municipi.",
                               "outline": [(41, 1, "Zones", 10), (42, 1, "Aparcament", 50)]},
}
CORPORA = [library.Corpus("cte", "CTE", jurisdiction="es"), library.Corpus("gencat", "Catalonia", jurisdiction="es/ct"),
           library.Corpus("poum_terrassa", "Terrassa", jurisdiction="es/ct/terrassa")]
SECTION_TEXT = {
    11: "Los edificios se compartimentarán en sectores de incendio. La superficie construida de cada sector no excederá de 2.500 m2 en uso Administrativo.",
    12: "La anchura libre de las escaleras previstas para la evacuación descendente será como mínimo 1,00 m para una ocupación de hasta 100 personas.",
}
BRIEF = "New office building in Terrassa, ground floor + 4, about 4,000 m2, 300 people, reinforced concrete."


@pytest.fixture(autouse=True)
def fake_library(monkeypatch):
    def outline(document_id, max_depth=2):
        return [{"id": i, "parent_id": None, "depth": d, "title": t, "page_start": p, "page_end": p}
                for i, d, t, p in DOCS[document_id]["outline"] if d <= max_depth]

    def documents(corpus_ids=None):
        return [{"id": k, "corpus_id": v["corpus_id"], "title": v["title"]} for k, v in DOCS.items()
                if corpus_ids is None or v["corpus_id"] in corpus_ids]

    monkeypatch.setattr(library, "corpora", lambda: CORPORA)
    monkeypatch.setattr(library, "corpora_for", lambda j, domain="building": [c for c in CORPORA if j == c.jurisdiction
                                                                              or j.startswith(c.jurisdiction + "/")])
    monkeypatch.setattr(library, "documents", documents)
    monkeypatch.setattr(library, "document", lambda d: next((x for x in documents() if x["id"] == d), None))
    monkeypatch.setattr(library, "outline", outline)
    monkeypatch.setattr(library, "scope_text", lambda d, max_chars=6000: DOCS[d]["scope"])
    monkeypatch.setattr(library, "own_parts", lambda doc, listed: {n: {"nodes": [n], "chars": len(SECTION_TEXT.get(n, ""))}
                                                                   for n in listed})
    monkeypatch.setattr(library, "nodes_text", lambda ids, max_chars=0: " ".join(SECTION_TEXT.get(n, "") for n in ids))
    monkeypatch.setattr(library, "existing_nodes", lambda ids: {i for d in DOCS.values() for i, *_ in d["outline"]} & set(ids))
    monkeypatch.setattr(library, "node", lambda n: {"id": n, "path": ["SI", f"node {n}"]})
    original = dossier.start_analysis
    monkeypatch.setattr(dossier, "start_analysis", lambda *a, **k: original(*a, **{**k, "wait": True}))


def script(model, messages, tools):
    """Fake model: answers by the kind of prompt."""
    prompt = messages[-1]["content"]
    if "extract the decisive facts" in prompt:
        return {"facts": {"use": {"value": "office", "quote": "New office building"},
                          "floors_above": {"value": "5", "quote": "ground floor + 4"},
                          "occupancy": {"value": "300", "quote": "300 people"},
                          "structure": {"value": "reinforced concrete", "quote": "made of concrete"},  # not verbatim
                          "works": {"value": "new building", "quote": ""}}}  # inferred
    if "You check whether a building project meets" in prompt:
        if "node 11" in prompt:
            return {"requirements": [
                {"requirement": "Sectors of at most 2,500 m2", "status": "complies", "project_quote": "about 4,000 m2",
                 "regulation_quote": "La superficie construida de cada sector no excederá de 2.500 m2",
                 "explanation": "Each floor is smaller."},
                {"requirement": "Invented rule", "status": "complies", "project_quote": "300 people",
                 "regulation_quote": "todas las plantas serán de madera", "explanation": "x"}]}  # not in the section
        return {"requirements": [
            {"requirement": "Stairs at least 1.00 m wide", "status": "does_not_comply",
             "project_quote": "stairs 0.90 m wide",  # not in the brief: becomes "missing data"
             "regulation_quote": "será como mínimo 1,00 m", "explanation": "Too narrow."}]}
    if "NO document of the library covers" in prompt:
        return {"gaps": [{"topic": "Workplace toilets", "regulation": "RD 486/1997"}]}
    if "# Document: DB SI" in prompt:
        sections = ["S11", "S12", "S999", "3"]  # S999 does not exist, "3" is not an id: dropped
        if "evacuation_height_m: 15" in prompt:
            sections.append("S14")
        return {"verdict": "applies", "reason": "Office use.", "facts_used": ["use", "bogus"], "sections": sections}
    if "# Document: RSCIEI" in prompt:
        return {"verdict": "not_applicable", "reason": "Not industrial.",
                "quote": "se aplica a los establecimientos industriales", "facts_used": ["use"], "sections": ["S21"]}
    if "# Document: DB SE-A" in prompt:  # an exclusion with invented words
        return {"verdict": "not_applicable", "reason": "No steel.", "quote": "no se aplica a hormigón armado",
                "facts_used": ["structure"], "sections": []}
    if "# Document: POUM" in prompt:
        return {"verdict": "check", "reason": "Zone unknown.", "facts_used": ["poum_zone"], "sections": ["S41"]}
    return "not json"


@pytest.fixture
def analysed(fake_llm):
    fake_llm.script = script
    project_id = dossier.create_project(None, "s1", "Office", BRIEF, "es/ct/terrassa")
    run_id = dossier.start_analysis(project_id, "en", None, "s1")
    assert runs.get(run_id)["status"] == "done", runs.get(run_id)["error"]
    return project_id


def test_quote_found_is_verbatim_but_tolerant_of_layout():
    source = "Este DB se aplica a los edifi-\ncios de  cualquier uso, «excepto» los industriales."
    assert dossier.quote_found("se aplica a los edificios de cualquier uso", source)
    assert dossier.quote_found("se aplica … \"excepto\" los industriales", source)
    assert not dossier.quote_found("se aplica a las viviendas", source)
    assert not dossier.quote_found("uso", source)  # too short to prove anything


def test_fact_extraction_confirms_only_quoted_facts(analysed):
    facts = dossier.facts(analysed)
    assert facts["use"]["value"] == "office" and facts["use"]["confirmed"] == 1
    assert facts["structure"]["value"] == "reinforced concrete" and facts["structure"]["confirmed"] == 0
    assert facts["structure"]["quote"] == ""  # its quote is not in the brief
    assert facts["works"]["confirmed"] == 0
    assert facts["poum_zone"]["value"] == ""
    # The triage sees confirmed facts only.
    known, unknown = dossier._facts_block(analysed)
    assert "use: office" in known and "structure" not in known and "- structure" in unknown
    assert "- location: Terrassa (Catalonia)" in known  # the location decides regional and municipal rules


def test_triage_enforces_the_quoted_exclusion_rule(analysed):
    decided = dossier.decisions(analysed)
    assert decided["cte/SI.pdf"]["verdict"] == "applies"
    assert decided["cte/SI.pdf"]["sections"] == [11, 12]
    assert decided["cte/SI.pdf"]["facts_used"] == ["use"]
    assert decided["cte/RSCIEI.pdf"]["verdict"] == "not_applicable"
    assert decided["cte/RSCIEI.pdf"]["sections"] == []
    assert decided["cte/SE-A.pdf"]["verdict"] == "check"  # quote not in the scope text
    assert decided["cte/SE-A.pdf"]["quote"] == ""
    assert "no quoted exclusion" in decided["cte/SE-A.pdf"]["reason"]
    assert decided["poum_terrassa/POUM.pdf"]["verdict"] == "check"
    assert dossier.last_run(analysed)["cost"] > 0  # every call is in the ledger


def test_unusable_reply_leaves_the_document_to_check(fake_llm, analysed):
    fake_llm.script = lambda m, msgs, t: "no json here"
    decision = dossier.triage_document(analysed, library.document("cte/SI.pdf"), "CTE", "en")
    assert decision["verdict"] == "check" and decision["sections"] == [11, 12, 14]


def test_gaps_and_retriage_is_idempotent(analysed):
    assert [g["regulation"] for g in dossier.gaps(analysed)] == ["RD 486/1997"]
    before = dossier.decisions(analysed)
    dossier.triage(analysed, "en")
    dossier.find_gaps(analysed, "en")
    after = dossier.decisions(analysed)
    assert {k: (v["verdict"], v["sections"]) for k, v in after.items()} == \
           {k: (v["verdict"], v["sections"]) for k, v in before.items()}
    assert len(dossier.gaps(analysed)) == 1


def test_changing_a_fact_retriages_and_records_the_diff(analysed):
    run_id = dossier.set_fact(analysed, "evacuation_height_m", "15", "en", None, "s1")
    assert run_id and runs.get(run_id)["status"] == "done"
    [change] = dossier.changes(analysed)
    assert (change["fact_key"], change["old_value"], change["new_value"]) == ("evacuation_height_m", "", "15")
    assert change["diff"] == [{"document_id": "cte/SI.pdf", "node_id": 14, "title": "SI 5 Intervención de bomberos",
                               "before": "", "after": "applies", "reason": ""}]
    # Confirming an inferred fact also counts as a change; setting the same confirmed value does not.
    assert dossier.set_fact(analysed, "structure", "reinforced concrete", "en", None, "s1")
    assert dossier.set_fact(analysed, "structure", "reinforced concrete", "en", None, "s1") is None
    assert len(dossier.changes(analysed)) == 2


def test_retriage_prompt_carries_the_previous_decision(fake_llm, analysed):
    fake_llm.calls.clear()
    dossier.set_fact(analysed, "evacuation_height_m", "15", "en", None, "s1")
    prompts = [c["messages"][-1]["content"] for c in fake_llm.calls]
    assert any("Previous decision for this document" in p and "evacuation_height_m: '' → '15'" in p for p in prompts)


def test_context_and_excluded_documents(fake_llm):
    fake_llm.script = script
    project_id = dossier.create_project(None, "s1", "Office", BRIEF, "es/ct/terrassa")
    assert dossier.context(project_id, "en") == ""
    assert dossier.excluded_documents(project_id) == set()
    dossier.start_analysis(project_id, "en", None, "s1")
    assert dossier.excluded_documents(project_id) == {"cte/RSCIEI.pdf"}  # by its own quoted scope
    text = dossier.context(project_id, "ca")
    assert "use=office" in text and "structure=reinforced concrete" in text.split("Assumed, not confirmed:")[1]
    assert "SI 3 Evacuación de ocupantes [12]" in text
    assert "RSCIEI" in text and "se aplica a los establecimientos industriales" in text
    assert "RD 486/1997" in text and "poum_zone" in text


def test_projects_belong_to_owner_or_session():
    a = dossier.create_project(None, "s1", "A", "x", "es/ct")
    user_id = users.create("ana", "secret1")
    b = dossier.create_project(user_id, "s1", "B", "x", "es/ct")
    assert [p["id"] for p in dossier.projects_for(None, "s1")] == [a]
    assert [p["id"] for p in dossier.projects_for(user_id, None)] == [b]
    assert dossier.project(b)["session_id"] is None


def test_jurisdictions_offer_catalonia_only():
    assert dossier.jurisdictions("ca") == [("es/ct/terrassa", "Terrassa (Catalunya)"),
                                           ("es/ct", "Catalunya (un altre municipi)")]


def test_load_demo_copies_the_snapshot_and_maps_sections(tmp_path, monkeypatch, fake_llm):
    snapshot = {
        "project": {"name": {"en": "Demo office", "ca": "Oficina demo"}, "brief": "Invented.", "jurisdiction": "es/ct/terrassa",
                    "files": [{"file_name": "brief.pdf", "text": BRIEF}]},
        "facts": [{"key": "use", "value": {"en": "office", "ca": "oficines"}, "source": "brief", "quote": "office",
                   "confirmed": 1}],
        "decisions": [{"document_id": "cte/SI.pdf", "verdict": "applies", "reason": {"en": "Office.", "ca": "Oficines."},
                       "quote": "", "facts_used": ["use"],
                       "sections": [{"id": 999, "title": "SI 3 Evacuación de ocupantes", "page_start": 20},  # id moved
                                    {"id": 11, "title": "SI 1 Propagación interior", "page_start": 5},
                                    {"id": 77, "title": "Gone", "page_start": 1}]},
                      {"document_id": "cte/Removed.pdf", "verdict": "applies", "reason": "x", "quote": "",
                       "facts_used": [], "sections": []}],
        "gaps": [{"topic": {"en": "Toilets", "ca": "Lavabos"}, "regulation": "RD 486/1997"}],
    }
    demo = tmp_path / "demo.json"
    demo.write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(dossier, "DEMO_FILE", demo)
    project_id = dossier.load_demo(None, "s9", "ca")
    assert dossier.project(project_id)["name"] == "Oficina demo"
    assert dossier.facts(project_id)["use"]["value"] == "oficines"
    assert dossier.decisions(project_id) == {"cte/SI.pdf": {"sections": [11, 12], "verdict": "applies", "reason": "Oficines.",
                                                            "quote": "", "facts_used": ["use"], "run_id": None}}
    assert dossier.gaps(project_id)[0]["topic"] == "Lavabos"
    assert dossier.load_demo(None, "s9", "en") == project_id  # one copy per visitor
    assert fake_llm.calls == []  # no cost


def test_report_markdown_and_pdf(analysed):
    md = dossier_report.markdown(analysed, "en")
    assert md.startswith("# Applicable regulations: Office")
    assert "DB SI Seguridad en caso de incendio: Office use." in md and "RD 486/1997" in md
    assert "Which POUM zone (clau) is the plot in?" in md
    assert dossier_report.pdf(analysed, "ca")[:4] == b"%PDF"


# --------------------------------------------------------------------------- pages


@pytest.fixture
def client():
    from rulebook.web.app import app

    return TestClient(app)


def test_pages_create_analyse_edit_and_report(client, fake_llm):
    fake_llm.script = script
    assert client.get("/projects").status_code == 200
    r = client.post("/projects", data={"name": "Office", "brief": BRIEF, "jurisdiction": "es/ct/terrassa"},
                    files=[("files", ("notes.txt", b"Basement car park with 30 spaces.", "text/plain"))])
    assert r.status_code == 200 and "/p/" in str(r.url)
    project_id = int(str(r.url).rsplit("/", 1)[-1])
    page = r.text
    assert "DB SI Seguridad en caso de incendio" in page and "/ask?project=%d" % project_id in page
    assert "SI 3 Evacuación de ocupantes" in page and "RD 486/1997" in page
    assert "30 spaces" in dossier.source_text(project_id)
    assert "fv-occupancy" in client.get(f"/p/{project_id}/facts/occupancy/edit").text
    r = client.post(f"/p/{project_id}/facts/evacuation_height_m", data={"value": "15"}, headers={"HX-Request": "true"})
    assert r.status_code == 204 and r.headers["HX-Redirect"] == f"/p/{project_id}"
    assert "SI 5 Intervención de bomberos" in client.get(f"/p/{project_id}/changes").text
    assert client.get(f"/p/{project_id}/report").status_code == 200
    assert client.get(f"/p/{project_id}/report.md").text.startswith("# ")
    assert client.get(f"/p/{project_id}/report.pdf").content[:4] == b"%PDF"
    # Someone else (a fresh session) may not see it.
    assert TestClient(client.app).get(f"/p/{project_id}").status_code == 403
    assert client.get("/p/9999").status_code == 404


def test_pages_reject_incomplete_projects_and_unknown_locations(client):
    r = client.post("/projects", data={"name": "X", "brief": "", "jurisdiction": "es/ct"}, follow_redirects=False)
    assert r.headers["location"] == "/projects?error=incomplete"
    r = client.post("/projects", data={"name": "X", "brief": "b", "jurisdiction": "de/by"}, follow_redirects=False)
    assert r.headers["location"] == "/projects?error=incomplete"


def test_demo_button_for_new_visitors(client, tmp_path, monkeypatch):
    monkeypatch.setattr(dossier, "DEMO_FILE", tmp_path / "missing.json")
    assert "/projects/demo" not in client.get("/projects").text
    demo = tmp_path / "demo.json"
    demo.write_text(json.dumps({"project": {"name": "Demo", "brief": "", "jurisdiction": "es/ct/terrassa"},
                                "facts": [], "decisions": [], "gaps": []}), encoding="utf-8")
    monkeypatch.setattr(dossier, "DEMO_FILE", demo)
    assert "/projects/demo" in client.get("/projects").text
    r = client.post("/projects/demo")
    assert r.status_code == 200 and "Demo" in r.text


# --- The user's review ---

def test_review_marks_sections_and_counts_progress(analysed):
    dossier.set_review(analysed, "cte/SI.pdf", 11, "complies", "Sectors drawn on plan A-101.")
    dossier.set_review(analysed, "cte/SI.pdf", 12, "action")
    v = dossier.view(analysed)
    si = next(d for d in v["documents"]["applies"] if d["id"] == "cte/SI.pdf")
    assert si["progress"] == {"complies": 1, "action": 1, "not_relevant": 0, "pending": 0, "total": 2,
                              "done": 1, "reviewed": 2, "percent": 100}
    assert si["sections"][0]["review"]["note"] == "Sectors drawn on plan A-101."
    assert v["review"]["total"] == 3 and v["review"]["pending"] == 1  # + the POUM section (to check)
    # A note alone keeps the mark; clearing both removes the row.
    dossier.set_review(analysed, "cte/SI.pdf", 11, note="")
    assert dossier.reviews(analysed)[("cte/SI.pdf", 11)]["status"] == "complies"
    dossier.set_review(analysed, "cte/SI.pdf", 11, status="")
    assert ("cte/SI.pdf", 11) not in dossier.reviews(analysed)
    # Only sections on the reading list, and known statuses.
    with pytest.raises(ValueError):
        dossier.set_review(analysed, "cte/SI.pdf", 14, "complies")
    with pytest.raises(ValueError):
        dossier.set_review(analysed, "cte/SI.pdf", 12, "applies")
    with pytest.raises(ValueError):
        dossier.set_review(analysed, "cte/nope.pdf", 0, "applies")
    # The review is known to Ask and written in the report.
    assert "The user's review so far" in dossier.context(analysed, "en")
    assert "Needs action" in dossier_report.markdown(analysed, "en")


def test_users_call_on_a_document_to_check(analysed):
    dossier.set_review(analysed, "poum_terrassa/POUM.pdf", 0, "not_relevant")
    v = dossier.view(analysed)
    assert [d["id"] for d in v["documents"]["not_applicable"] if d["call"] == "not_relevant"] == ["poum_terrassa/POUM.pdf"]
    assert "poum_terrassa/POUM.pdf" in dossier.excluded_documents(analysed)  # Ask no longer searches it
    assert v["review"]["total"] == 2  # its sections leave the review
    summary = dossier.summary(analysed)  # the project list's cheap counts agree with the page
    assert summary == {k: v["counts"][k] for k in ("applies", "check", "not_applicable", "sections")}
    dossier.set_review(analysed, "poum_terrassa/POUM.pdf", 0, "applies")
    assert "poum_terrassa/POUM.pdf" in [d["id"] for d in dossier.view(analysed)["documents"]["applies"]]
    with pytest.raises(ValueError):
        dossier.set_review(analysed, "poum_terrassa/POUM.pdf", 0, "complies")  # not a call on a document


def test_reviews_survive_a_new_analysis(fake_llm, analysed):
    dossier.set_review(analysed, "cte/SI.pdf", 12, "action", "Stair width")
    dossier.triage(analysed, "en")
    assert dossier.reviews(analysed)[("cte/SI.pdf", 12)] ["note"] == "Stair width"


def test_review_page_marks_toggle_and_rest(client, fake_llm):
    fake_llm.script = script
    r = client.post("/projects", data={"name": "Office", "brief": BRIEF, "jurisdiction": "es/ct/terrassa"})
    project_id = int(str(r.url).rsplit("/", 1)[-1])
    assert 'data-status="pending"' in r.text and "step-review" in r.text
    htmx = {"HX-Request": "true"}
    r = client.post(f"/p/{project_id}/review", data={"document_id": "cte/SI.pdf", "node": "11", "status": "action"},
                    headers=htmx)
    assert r.status_code == 200 and 'class="rdoc' in r.text and 'hx-swap-oob="true"' in r.text
    assert dossier.reviews(project_id)[("cte/SI.pdf", 11)]["status"] == "action"
    client.post(f"/p/{project_id}/review", data={"document_id": "cte/SI.pdf", "node": "11", "status": "action"},
                headers=htmx)  # the same mark again: undone
    assert ("cte/SI.pdf", 11) not in dossier.reviews(project_id)
    client.post(f"/p/{project_id}/review", data={"document_id": "cte/SI.pdf", "node": "rest", "status": "complies"},
                headers=htmx)
    assert {k: x["status"] for k, x in dossier.reviews(project_id).items()} == {("cte/SI.pdf", 11): "complies",
                                                                               ("cte/SI.pdf", 12): "complies"}
    r = client.post(f"/p/{project_id}/review", data={"document_id": "poum_terrassa/POUM.pdf", "node": "0",
                                                      "status": "not_relevant"}, headers=htmx)
    assert r.status_code == 204 and r.headers["HX-Redirect"] == f"/p/{project_id}"
    assert client.post(f"/p/{project_id}/review", data={"document_id": "cte/SI.pdf", "node": "14",
                                                         "status": "complies"}).status_code == 400
    assert TestClient(client.app).post(f"/p/{project_id}/review", data={"document_id": "cte/SI.pdf", "node": "11",
                                                                         "status": "complies"}).status_code == 403


# --- The automatic compliance check ---

def test_check_keeps_only_quoted_requirements_and_verdicts(analysed):
    assert dossier.check_estimates(analysed, ["cte/SI.pdf"])["cte/SI.pdf"]["sections"] == 2
    run_id = dossier.start_check(analysed, "cte/SI.pdf", "en", None, "s1", wait=True)
    assert runs.get(run_id)["status"] == "done", runs.get(run_id)["error"]
    found = dossier.checks(analysed)
    first, second = found[("cte/SI.pdf", 11)], found[("cte/SI.pdf", 12)]
    assert [r["requirement"] for r in first["requirements"]] == ["Sectors of at most 2,500 m2"]  # invented one dropped
    assert first["suggestion"] == "complies" and first["requirements"][0]["project_quote"] == "about 4,000 m2"
    assert second["requirements"][0]["status"] == "missing_data"  # its project quote is not in the documents
    assert second["requirements"][0]["project_quote"] == "" and second["suggestion"] == "missing_data"
    si = next(d for d in dossier.view(analysed)["documents"]["applies"] if d["id"] == "cte/SI.pdf")
    assert si["check"]["sections"] == 2 and si["check"]["complies"] == 1 and not si["check"]["stale"]
    assert dossier.reviews(analysed) == {}  # a suggestion never sets the user's mark
    dossier.update_project(analysed, "Office", BRIEF + " Changed.")
    si = next(d for d in dossier.view(analysed)["documents"]["applies"] if d["id"] == "cte/SI.pdf")
    assert si["check"]["stale"]


def test_check_stops_at_the_spending_limit(analysed):
    result = dossier.check_document(analysed, "cte/SI.pdf", "en", over_limit=lambda: True)
    assert result == {"project_id": analysed, "checked": 0, "skipped": 2}
    assert dossier.checks(analysed) == {}


def test_check_page_start_and_accept(client, fake_llm):
    fake_llm.script = script
    r = client.post("/projects", data={"name": "Office", "brief": BRIEF, "jurisdiction": "es/ct/terrassa"})
    project_id = int(str(r.url).rsplit("/", 1)[-1])
    assert "Check this regulation (2 sections" in r.text
    original = dossier.start_check
    import rulebook.web.routes_dossier as routes
    routes.dossier.start_check = lambda *a, **k: original(*a, **{**k, "wait": True})
    try:
        r = client.post(f"/p/{project_id}/check", data={"document_id": "cte/SI.pdf"})
    finally:
        routes.dossier.start_check = original
    assert r.status_code == 200 and "Suggested: complies" in r.text and "Accept suggestions (1)" in r.text
    client.post(f"/p/{project_id}/review", data={"document_id": "cte/SI.pdf", "node": "accept"},
                headers={"HX-Request": "true"})
    assert dossier.reviews(project_id) == {("cte/SI.pdf", 11): {**dossier.reviews(project_id)[("cte/SI.pdf", 11)],
                                                                "status": "complies"}}  # "missing data" left to the user
    assert client.post(f"/p/{project_id}/check", data={"document_id": "nope.pdf"}).status_code == 404
