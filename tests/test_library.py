"""Library area: ingest (bookmarks, headings, commentary), outline, section and scope text,
search (keyword, hybrid with fake embeddings, filters, RRF), page images, and the pages.

Small PDFs are generated here with PyMuPDF into a temporary library folder.
"""

import time

import pymupdf
import pytest
from fastapi.testclient import TestClient

from rulebook import costs, db, ingest, library, runs, settings, users

CORPORA = """
[[corpus]]
id = "national"
jurisdiction = "es"
name = "National"
names = { ca = "Estatal" }
description = "National rules."

[[corpus]]
id = "regional"
jurisdiction = "es/ct"
name = "Regional"
description = "Regional rules."

[[corpus]]
id = "town"
jurisdiction = "es/ct/terrassa"
name = "Town"
description = "Town plan."
"""

FILLER = "Texto de relleno para que el cuerpo del documento tenga el tamano dominante de diez puntos."


def make_pdf(path, pages, toc=None):
    """pages: list of pages, each a list of (text, size, bold)."""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=595, height=842)
        y = 80
        for text, size, bold in lines:
            page.insert_text((60, y), text, fontsize=size, fontname="hebo" if bold else "helv")
            y += size * 1.6 + (6 if bold else 0)
    if toc:
        doc.set_toc(toc)
    doc.save(path)
    doc.close()


def body(n=6):
    return [(FILLER, 10, False)] * n


@pytest.fixture
def lib(tmp_path, monkeypatch):
    """A library folder with three PDFs (one per kind of structure), parsed into library.db."""
    root = tmp_path / "library"
    for corpus in ("national", "regional", "town"):
        (root / corpus).mkdir(parents=True)
    (tmp_path / "corpora.toml").write_text(CORPORA, encoding="utf-8")
    monkeypatch.setattr(settings, "LIBRARY_DIR", root)
    monkeypatch.setattr(settings, "CORPORA_FILE", tmp_path / "corpora.toml")

    # 1. Bookmarks.
    make_pdf(root / "national" / "Rampas.pdf", [
        [("1 Ambito de aplicacion", 12, True), ("Este documento se aplica a edificios de uso publico.", 10, False), *body(3)],
        [("2 Rampas", 12, True), ("La pendiente de las rampas sera del 10 por ciento como maximo.", 10, False), *body(3)],
        [("2.1 Mesetas", 11, True), ("Las mesetas tendran una longitud de 1,50 m como minimo.", 10, False), *body(3)],
    ], toc=[[1, "1 Ambito de aplicacion", 1], [1, "2 Rampas", 2], [2, "2.1 Mesetas", 3]])
    # 2. No bookmarks: headings (bold, larger chapters; bold body-size articles).
    make_pdf(root / "regional" / "Codi.pdf", [
        [("CAPITOL 1. DISPOSICIONS", 14, True), ("Article 1. Ambit d'aplicacio", 10, True),
         ("Aquest codi s'aplica als edificis d'habitatges de Catalunya.", 10, False), *body(3),
         ("Article 2. Definicions", 10, True), *body(3)],
        [("CAPITOL 2. APARCAMENT", 14, True), ("Article 3. Aparcament de bicicletes", 10, True),
         ("Cal preveure una placa d'aparcament de bicicletes per habitatge.", 10, False), *body(3)],
    ])
    # 3. A commented edition: commentary in 8 pt.
    make_pdf(root / "national" / "Comentado.pdf", [
        [("Documento basico con comentarios", 10, False), ("1 Escaleras", 12, True),
         ("El ancho de la escalera de evacuacion sera de 1,00 m como minimo.", 10, False), *body(4),
         ("Comentario: el ancho se mide entre paramentos.", 8, False),
         ("Este comentario no es texto reglamentario.", 8, False), *body(4)],
        [("2 Pasillos", 12, True), ("Los pasillos tendran un ancho de 1,20 m.", 10, False), *body(4)],
    ])
    result = ingest.sync()
    assert result == {"parsed": 3, "unchanged": 0, "removed": 0, "failed": [], "empty": []}
    return root


def doc_ids():
    return {d["file_name"]: d["id"] for d in library.documents()}


# --------------------------------------------------------------------------- ingest

def test_corpora_and_jurisdiction(lib):
    assert [c.id for c in library.corpora()] == ["national", "regional", "town"]
    assert library.corpora()[0].label("ca") == "Estatal" and library.corpora()[0].label("de") == "National"
    assert [c.id for c in library.corpora_for("es/ct/terrassa")] == ["national", "regional", "town"]
    assert [c.id for c in library.corpora_for("es/ct")] == ["national", "regional"]
    assert library.corpora_for("es/ct", domain="food") == []


def test_bookmarks_give_the_outline_and_pages(lib):
    d = library.document("national/Rampas.pdf")
    assert d["structure"] == "bookmarks" and d["pages"] == 3 and d["nodes"] == 3
    tree = library.outline(d["id"], max_depth=2)
    assert [(n["title"], n["depth"], n["page_start"], n["page_end"]) for n in tree] == [
        ("1 Ambito de aplicacion", 1, 1, 1), ("2 Rampas", 1, 2, 3), ("2.1 Mesetas", 2, 3, 3)]
    assert len(library.outline(d["id"], max_depth=1)) == 2
    leaf = library.node(tree[2]["id"])
    assert leaf["path"] == ["2 Rampas", "2.1 Mesetas"] and leaf["document_id"] == d["id"]


def test_headings_fallback_without_bookmarks(lib):
    d = library.document("regional/Codi.pdf")
    assert d["structure"] == "headings"
    tree = library.outline(d["id"])
    assert [(n["title"], n["depth"]) for n in tree] == [
        ("CAPITOL 1. DISPOSICIONS", 1), ("Article 1. Ambit d'aplicacio", 2), ("Article 2. Definicions", 2),
        ("CAPITOL 2. APARCAMENT", 1), ("Article 3. Aparcament de bicicletes", 2)]


def test_commentary_by_font_size(lib):
    d = library.document("national/Comentado.pdf")
    assert d["commentary_passages"] >= 1
    with db.library() as con:
        kinds = {r["kind"]: r["text"] for r in con.execute("SELECT kind, text FROM passages WHERE document_id=?", (d["id"],))}
    assert "el ancho se mide entre paramentos" in kinds["commentary"]
    assert set(kinds) == {"binding", "commentary"}
    # Documents that are not commented editions have no commentary, even with small text.
    assert library.document("national/Rampas.pdf")["commentary_passages"] == 0


def test_section_text_has_page_markers_and_commentary(lib):
    first = library.outline("national/Comentado.pdf")[0]
    section = library.section_text(first["id"])
    assert section["text"].startswith("[p. 1]\n1 Escaleras")
    assert "[commentary] Comentario: el ancho se mide" in section["text"]
    assert not section["truncated"] and section["passage_ids"]
    # A node includes the nodes below it; the text is cut at max_chars.
    rampas = library.outline("national/Rampas.pdf")[1]
    whole = library.section_text(rampas["id"])["text"]
    assert "[p. 2]" in whole and "[p. 3]" in whole and "Mesetas" in whole
    short = library.section_text(rampas["id"], max_chars=120)
    assert short["truncated"] and len(short["text"]) <= 120
    assert library.section_text(999999)["node"] is None


def test_scope_text(lib):
    scope = library.scope_text("regional/Codi.pdf")
    assert scope.startswith("CAPITOL 1. DISPOSICIONS › Article 1. Ambit d'aplicacio")
    assert "edificis d'habitatges" in scope and "bicicletes" not in scope
    assert "edificios de uso publico" in library.scope_text("national/Rampas.pdf")
    # No scope article: the first pages.
    assert library.scope_text("national/Comentado.pdf", max_chars=300).startswith("[p. 1]")


def test_split_overlaps_and_respects_size():
    text = " ".join(f"Frase numero {i} del texto." for i in range(200))
    pieces = ingest.split(text, size=300, overlap=60)
    assert all(len(p) <= 300 for p in pieces) and len(pieces) > 10
    assert pieces[1][:20] in pieces[0]  # overlap
    assert ingest.split("corto") == ["corto"] and ingest.split("  ") == []


def test_sync_is_incremental_and_removes_missing_files(lib):
    assert ingest.sync() == {"parsed": 0, "unchanged": 3, "removed": 0, "failed": [], "empty": []}
    (lib / "town" / "Codi.pdf").write_bytes((lib / "regional" / "Codi.pdf").read_bytes())
    (lib / "national" / "Rampas.pdf").unlink()
    assert ingest.sync() == {"parsed": 1, "unchanged": 2, "removed": 1, "failed": [], "empty": []}
    assert set(doc_ids()) == {"Codi.pdf", "Comentado.pdf"} and len(library.documents(["town"])) == 1


# --------------------------------------------------------------------------- search

def test_keyword_search_without_embeddings(lib, fake_llm):
    hits, usage = library.search("pendiente de la rampa", ["national", "regional"], hybrid=True)
    assert usage == [] and not fake_llm.calls  # no embeddings: no paid request
    top = hits[0]
    assert top.document_id == "national/Rampas.pdf" and top.page == 2 and top.section == "2 Rampas"
    assert top.keyword_rank == 1 and top.vector_rank is None and top.similarity is None
    assert top.keyword_score > 0 and top.score == pytest.approx(1 / (settings.RRF_CONSTANT + 1))
    assert top.corpus_id == "national" and top.file_name == "Rampas.pdf" and top.title == "Rampas" and top.kind == "binding"


def test_search_filters_before_ranking(lib):
    hits, _ = library.search("aparcament bicicletes", ["national"])
    assert all(h.corpus_id == "national" for h in hits)
    hits, _ = library.search("aparcament bicicletes", ["regional"])
    assert hits[0].document_id == "regional/Codi.pdf"
    hits, _ = library.search("ancho", ["national"], document_ids=["national/Rampas.pdf"])
    assert all(h.document_id == "national/Rampas.pdf" for h in hits)
    assert library.search("ancho", ["national"], document_ids=[]) == ([], [])
    assert library.search("ancho", []) == ([], [])


def test_query_is_sanitised():
    assert library.fts_query('Ancho "escalera" AND (evacuación)*') == '"ancho"* OR "escalera"* OR "evacuacion"*'
    assert library.fts_query("de la y el of the") == ""
    assert library.fts_query("SI 3 m") == '"si" OR "3"'


def test_hybrid_search_with_fake_embeddings(lib, fake_llm):
    estimate = ingest.embedding_estimate()
    assert estimate["passages"] > 0 and estimate["cost"] > 0
    result = ingest.embed_missing()
    assert result["embedded"] == estimate["passages"] and ingest.embedding_estimate()["passages"] == 0
    assert costs.by_model("account='library'", ())[0]["requests"] >= 1
    assert library.has_embeddings()

    hits, usage = library.search("pendiente de las rampas", ["national", "regional"], hybrid=True)
    assert len(usage) == 1 and usage[0].model == settings.EMBEDDING_MODEL
    assert any(h.vector_rank is not None for h in hits)
    for h in hits:  # RRF: the score is the sum of 1 / (K + rank) over both rankings
        expected = sum(1 / (settings.RRF_CONSTANT + r) for r in (h.keyword_rank, h.vector_rank) if r)
        assert h.score == pytest.approx(expected)
    assert hits == sorted(hits, key=lambda h: -h.score)
    both = [h for h in hits if h.keyword_rank and h.vector_rank]
    assert both and both[0].similarity is not None
    # Keyword-only on request; vector filter respects the documents.
    hits, usage = library.search("pendiente", ["national"], hybrid=False)
    assert usage == [] and all(h.vector_rank is None for h in hits)
    hits, _ = library.search("zzzz", ["regional"], hybrid=True)
    assert hits and all(h.document_id == "regional/Codi.pdf" for h in hits)  # vector side only

    # Re-parsing keeps the embeddings of unchanged passages.
    ingest.sync(rebuild=True)
    assert ingest.embedding_estimate()["passages"] == 0


def test_passage(lib):
    hit = library.search("mesetas", ["national"])[0][0]
    p = library.passage(hit.passage_id)
    assert p["text"] == hit.text and p["page"] == 3 and p["keyword_rank"] is None and p["node_id"]
    assert library.passage(10**9) is None


# --------------------------------------------------------------------------- files and pages

def test_page_png_highlights_the_passage(lib):
    png, rects = library.page_png("national/Rampas.pdf", 2, "La pendiente de las rampas sera del 10 por ciento como maximo.")
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and rects
    assert all(0 <= v <= 1 for r in rects for v in r) and rects[0][1] < 0.2
    assert library.page_png("national/Rampas.pdf", 2)[1] == []
    with pytest.raises(ValueError):
        library.page_png("national/Rampas.pdf", 9)
    with pytest.raises(ValueError):
        library.file_path("../corpora.toml")


def test_summary(lib):
    s = library.summary()
    assert s["documents"] == 3 and s["pages"] == 7 and s["passages"] > 0 and s["commentary_passages"] >= 1
    assert s["embedded_passages"] == 0 and s["words"] > 0


# --------------------------------------------------------------------------- pages

def admin_client():
    users.create("boss", "secret1", "Boss", role=settings.ADMIN_ROLE)
    client = TestClient(_app())
    assert client.post("/login", data={"username": "boss", "password": "secret1"}).status_code == 200
    return client


def _app():
    from rulebook.web.app import app

    return app


def wait(run_id):
    for _ in range(200):
        if runs.is_finished(run_id):
            return runs.get(run_id)
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_library_pages_for_everyone(lib):
    client = TestClient(_app())
    page = client.get("/library")
    assert page.status_code == 200 and "Rampas" in page.text and "keyword" in page.text
    assert "/library/upload" not in page.text  # no admin tools
    assert "Estatal" in TestClient(_app()).get("/library", headers={"accept-language": "ca"}).text
    doc = client.get("/library/doc/national/Rampas.pdf?page=2")
    assert doc.status_code == 200 and "2.1 Mesetas" in doc.text and "/library/page/national/Rampas.pdf/2.png" in doc.text
    pdf = client.get("/library/file/national/Rampas.pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
    assert "inline" in pdf.headers["content-disposition"]
    assert "attachment" in client.get("/library/file/national/Rampas.pdf?download=1").headers["content-disposition"]
    image = client.get("/library/page/national/Rampas.pdf/2.png?hl=pendiente de las rampas")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert client.get("/library/page/national/Rampas.pdf/9.png").status_code == 404
    assert client.get("/library/doc/national/Nothing.pdf").status_code == 404


def test_source_viewer(lib):
    client = TestClient(_app())
    hit = library.search("mesetas", ["national"])[0][0]
    fragment = client.get(f"/source/{hit.passage_id}")
    assert fragment.status_code == 200 and "<html" not in fragment.text
    assert "/library/file/national/Rampas.pdf#page=3" in fragment.text and "?download=1" in fragment.text
    assert f"3.png?passage={hit.passage_id}" in fragment.text and "Mesetas" in fragment.text
    full = client.get(f"/source/{hit.passage_id}?full=1")
    assert "<html" in full.text and "Mesetas" in full.text
    assert client.get("/source/999999").status_code == 404
    image = client.get(f"/library/page/national/Rampas.pdf/3.png?passage={hit.passage_id}")
    assert image.status_code == 200


def test_admin_actions_are_guarded(lib):
    client = TestClient(_app())
    for method, url in (("post", "/library/rebuild"), ("get", "/library/rebuild"), ("get", "/library/embed"),
                        ("post", "/library/embed"), ("post", "/library/remove/national/Rampas.pdf")):
        assert getattr(client, method)(url).status_code == 403, url
    users.create("ana", "secret1")
    client.post("/login", data={"username": "ana", "password": "secret1"})
    assert client.post("/library/rebuild").status_code == 403
    assert library.document("national/Rampas.pdf")


def test_admin_upload_remove_rebuild_and_embed(lib, tmp_path, fake_llm):
    client = admin_client()
    assert "/library/upload" in client.get("/library").text
    make_pdf(tmp_path / "Nueva.pdf", [[("1 Objeto", 12, True), ("Texto nuevo sobre ventilacion.", 10, False), *body(3)]])
    response = client.post("/library/upload", data={"corpus": "town"}, follow_redirects=False,
                           files={"file": ("Nueva.pdf", (tmp_path / "Nueva.pdf").read_bytes(), "application/pdf")})
    assert response.status_code == 303 and response.headers["location"].startswith("/library?run=")
    run = wait(response.headers["location"].split("=")[1])
    assert run["status"] == "done" and run["kind"] == "ingest"
    assert library.document("town/Nueva.pdf") and (lib / "town" / "Nueva.pdf").exists()
    assert any(e["type"] == "progress" for e in runs.events(run["id"]))
    # Wrong uploads.
    bad = client.post("/library/upload", data={"corpus": "town"}, follow_redirects=False,
                      files={"file": ("x.txt", b"hello", "text/plain")})
    assert bad.headers["location"] == "/library?error=library.not_pdf"
    bad = client.post("/library/upload", data={"corpus": "nope"}, follow_redirects=False,
                      files={"file": ("x.pdf", b"%PDF-1.7", "application/pdf")})
    assert bad.headers["location"] == "/library?error=library.bad_corpus"

    # Remove: a confirmation page, then the document and its file are gone.
    assert "Nueva" in client.get("/library/remove/town/Nueva.pdf").text
    client.post("/library/remove/town/Nueva.pdf")
    assert library.document("town/Nueva.pdf") is None and not (lib / "town" / "Nueva.pdf").exists()

    # Rebuild.
    assert client.get("/library/rebuild").status_code == 200
    run = wait(client.post("/library/rebuild", follow_redirects=False).headers["location"].split("=")[1])
    assert run["status"] == "done"

    # Embed: the estimate is shown; nothing is spent without the confirmation.
    estimate = ingest.embedding_estimate()
    page = client.get("/library/embed")
    assert costs.format_usd(estimate["cost"]) in page.text
    assert client.post("/library/embed", follow_redirects=False).headers["location"] == "/library/embed"
    assert ingest.embedding_estimate()["passages"] == estimate["passages"]
    response = client.post("/library/embed", data={"confirm": "yes"}, follow_redirects=False)
    run = wait(response.headers["location"].split("=")[1])
    assert run["status"] == "done" and ingest.embedding_estimate()["passages"] == 0
    assert "keyword" not in client.get("/library").text.split("<main")[1].split("Documents")[0]


def test_a_damaged_pdf_is_skipped_and_reported(lib):
    """One unreadable file must not block the others (it is reported, not stored)."""
    (settings.LIBRARY_DIR / "town" / "Damaged.pdf").write_bytes(b"%PDF-1.7 this is not a real pdf")
    result = ingest.sync()
    assert result["failed"] == ["town/Damaged.pdf"]
    assert library.document("town/Damaged.pdf") is None
    assert ingest.sync()["unchanged"] == 3  # the others are untouched, and nothing is blocked


def _two_column_pdf(path, toc=None):
    doc = pymupdf.open()
    for page_number in range(2):
        page = doc.new_page()  # 595 pt wide: columns at 50-270 and 320-540
        page.insert_text((50, 70), f"Article {page_number + 1} Title across the whole width", fontsize=10,
                         fontname="hebo")
        for i in range(8):
            page.insert_text((50, 100 + 14 * i), f"left column sentence {i} of the article text", fontsize=10)
            page.insert_text((320, 100 + 14 * i), f"right column sentence {i} of the article text", fontsize=10)
    if toc:
        doc.set_toc(toc)
    doc.save(path)


def test_two_columns_are_read_one_after_the_other(tmp_path):
    path = tmp_path / "columns.pdf"
    _two_column_pdf(path)
    text = " ".join(p.text for p in ingest.parse(path).passages if p.page == 1)
    assert text.index("left column sentence 7") < text.index("right column sentence 0")
    assert "left column sentence 0 of the article text right column" not in text  # no row mixes both columns


def test_leftover_bookmarks_are_ignored(tmp_path):
    path = tmp_path / "leftovers.pdf"
    _two_column_pdf(path, toc=[[1, "portada.pdf", 1], [1, "P", 2], [1, "R", 2]])
    parsed = ingest.parse(path)
    assert parsed.structure == "headings"
    assert [n.title for n in parsed.nodes] == ["Article 1 Title across the whole width",
                                               "Article 2 Title across the whole width"]


def test_own_parts_leave_out_listed_subsections(lib):
    doc, parent, child = next((d["id"], n, m) for d in library.documents() for nodes in [library.outline(d["id"], 9)]
                              for n in nodes for m in nodes if m["parent_id"] == n["id"])
    both = library.own_parts(doc, [parent["id"], child["id"]])
    alone = library.own_parts(doc, [parent["id"]])
    assert child["id"] not in both[parent["id"]]["nodes"] and child["id"] in alone[parent["id"]]["nodes"]
    assert both[parent["id"]]["chars"] + both[child["id"]]["chars"] <= alone[parent["id"]]["chars"] + 1
    assert library.nodes_text(both[child["id"]]["nodes"])
    assert library.existing_nodes([parent["id"], child["id"], 10**9]) == {parent["id"], child["id"]}


def test_passages_in_one_query_keep_the_order(lib):
    ids = library.section_text(library.outline(library.documents()[0]["id"], 1)[0]["id"])["passage_ids"][:3]
    assert [p["passage_id"] for p in library.passages(list(reversed(ids)) + [10**9])] == list(reversed(ids))
    assert library.passages(ids[:1])[0] == library.passage(ids[0])
