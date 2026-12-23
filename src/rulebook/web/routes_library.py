"""Pages of the library area: the list of documents, a document with its outline and pages,
the PDF itself, page images with a highlighted passage, and the source viewer used by every
area (`/source/{passage_id}`).

Everyone may read the library. Only the admin changes it (`require_admin`):
- upload a PDF into a corpus (replaces a document with the same name), parsed in a run;
- remove a document (after a confirmation; the file is deleted from library/ too);
- rebuild: parse every document again (free; embeddings of unchanged passages are kept);
- embed the passages without embedding (paid: the estimate is shown and must be confirmed).
Long work runs as a run ("ingest" / "embed"); the page follows it with Rulebook.follow.
"""

from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from rulebook import costs, ingest, library, runs, settings
from rulebook.web.common import read_visitor, render, require_admin

router = APIRouter()

_MESSAGES = {"removed": "library.removed", "done": "library.run_done"}
_ERRORS = {"library.bad_corpus", "library.not_pdf", "library.too_big", "library.busy"}


def _document_or_404(request: Request, document_id: str) -> dict:
    document = library.document(document_id)
    if not document:
        raise HTTPException(404, read_visitor(request).t("common.not_found"))
    return document


def _corpus_labels(lang: str) -> dict[str, str]:
    return {c.id: c.label(lang) for c in library.corpora()}


# --------------------------------------------------------------------------- reading

@router.get("/library")
def library_page(request: Request, run: str = "", msg: str = "", error: str = "", failed: str = "", empty: str = ""):
    documents = library.documents()
    groups = [(c, [d for d in documents if d["corpus_id"] == c.id]) for c in library.corpora()]
    return render(request, "library_index.html", groups=groups, totals=library.summary(),
                  failed=[f for f in failed.split("|") if f], empty=[e for e in empty.split("|") if e],
                  embedded=library.has_embeddings(), run=run if run.isalnum() else "",
                  message=_MESSAGES.get(msg), error=error if error in _ERRORS else None,
                  max_mb=settings.MAX_UPLOAD_MB)


@router.get("/library/search")
def search_page(request: Request, q: str = "", corpus: str = ""):
    """Keyword search of the library without asking the model (free): an htmx fragment, or the
    library page's own URL for a normal request. Results open in the source drawer."""
    if not request.headers.get("hx-request"):
        return RedirectResponse("/library", status_code=303)
    visitor = read_visitor(request)
    corpora = [c.id for c in library.corpora()]
    chosen = [corpus] if corpus in corpora else corpora
    hits = library.search(q[:300], chosen, hybrid=False, k=20)[0] if q.strip() and library.fts_query(q) else []
    return render(request, "library_search.html", q=q, hits=hits, labels=_corpus_labels(visitor.lang))


@router.get("/library/doc/{document_id:path}")
def document_page(request: Request, document_id: str, page: int = 1):
    visitor = read_visitor(request)
    document = _document_or_404(request, document_id)
    page = min(max(page, 1), max(document["pages"], 1))
    return render(request, "library_doc.html", doc=document, page=page,
                  outline=library.outline(document_id, max_depth=3),
                  corpus=_corpus_labels(visitor.lang).get(document["corpus_id"], document["corpus_id"]))


@router.get("/library/file/{document_id:path}")
def document_file(request: Request, document_id: str, download: bool = False):
    document = _document_or_404(request, document_id)
    path = library.file_path(document_id)
    if not path.exists():
        raise HTTPException(404, read_visitor(request).t("common.not_found"))
    return FileResponse(path, media_type="application/pdf", filename=document["file_name"],
                        content_disposition_type="attachment" if download else "inline")


@router.get("/library/page/{document_id:path}/{page:int}.png")
def page_image(request: Request, document_id: str, page: int, hl: str = "", passage: int = 0):
    """A page as PNG. `hl` = text to highlight, or `passage` = id of the passage to highlight."""
    _document_or_404(request, document_id)
    if passage:
        found = library.passage(passage)
        hl = found["text"] if found and found["document_id"] == document_id else hl
    try:
        png, _ = library.page_png(document_id, page, hl[:2000] or None)
    except (ValueError, FileNotFoundError, RuntimeError):  # bad page, file gone, unreadable file
        raise HTTPException(404, read_visitor(request).t("common.not_found"))
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/source/{passage_id:int}")
def source(request: Request, passage_id: int, full: bool = False):
    """The source viewer: an HTML fragment for the drawer, or a whole page with ?full=1."""
    visitor = read_visitor(request)
    found = library.passage(passage_id)
    if not found:
        raise HTTPException(404, visitor.t("common.not_found"))
    corpus = _corpus_labels(visitor.lang).get(found["corpus_id"], found["corpus_id"])
    return render(request, "source_page.html" if full else "source.html", p=found, corpus=corpus)


# --------------------------------------------------------------------------- admin

def _start(request: Request, kind: str, work) -> RedirectResponse:
    """Start a library job; only one runs at a time (a second would overlap its writes)."""
    visitor = require_admin(request)
    try:
        run_id = runs.start(kind, work, owner_id=visitor.user_id, session_id=visitor.session_id)
    except runs.Busy:
        return RedirectResponse("/library?error=library.busy", status_code=303)
    return RedirectResponse(f"/library?run={run_id}", status_code=303)


def _sync_work(status: str, rebuild: bool):
    def work(run: runs.Run) -> dict:
        run.emit("status", text=status)
        return ingest.sync(rebuild=rebuild, progress=lambda done, total, text: run.emit(
            "progress", done=done, total=total, text=text))
    return work


def _readable_pdf(data: bytes) -> bool:
    """True if PyMuPDF opens the file and it has pages (checked before it goes into library/)."""
    import pymupdf

    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            return pdf.page_count > 0
    except Exception:  # noqa: BLE001 — any parse error means "not a usable PDF"
        return False


@router.post("/library/upload")
async def upload(request: Request, corpus: str = Form(...), file: UploadFile = File(...)):
    visitor = require_admin(request)
    name = Path(file.filename or "").name.strip()
    if corpus not in {c["id"] for c in ingest.load_corpora()}:
        return RedirectResponse("/library?error=library.bad_corpus", status_code=303)
    if not name.lower().endswith(".pdf"):
        return RedirectResponse("/library?error=library.not_pdf", status_code=303)
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        return RedirectResponse("/library?error=library.too_big", status_code=303)
    if not data.startswith(b"%PDF") or not _readable_pdf(data):
        return RedirectResponse("/library?error=library.not_pdf", status_code=303)
    folder = settings.LIBRARY_DIR / corpus
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return _start(request, "ingest", _sync_work(visitor.t("library.parsing"), rebuild=False))


@router.get("/library/remove/{document_id:path}")
def remove_confirm(request: Request, document_id: str):
    require_admin(request)
    document = _document_or_404(request, document_id)
    return render(request, "library_confirm.html", action="remove", doc=document)


@router.post("/library/remove/{document_id:path}")
def remove(request: Request, document_id: str):
    require_admin(request)
    _document_or_404(request, document_id)
    ingest.remove(document_id, delete_file=True)
    library.forget_caches()
    return RedirectResponse("/library?msg=removed", status_code=303)


@router.get("/library/rebuild")
def rebuild_confirm(request: Request):
    require_admin(request)
    return render(request, "library_confirm.html", action="rebuild", files=len(ingest.library_files()))


@router.post("/library/rebuild")
def rebuild(request: Request):
    visitor = require_admin(request)
    return _start(request, "ingest", _sync_work(visitor.t("library.parsing"), rebuild=True))


@router.get("/library/embed")
def embed_confirm(request: Request):
    require_admin(request)
    estimate = ingest.embedding_estimate()
    return render(request, "library_confirm.html", action="embed", estimate=estimate,
                  cost=costs.format_usd(estimate["cost"]))


@router.post("/library/embed")
def embed(request: Request, confirm: str = Form("")):
    visitor = require_admin(request)
    if confirm != "yes":
        return RedirectResponse("/library/embed", status_code=303)
    status = visitor.t("library.embedding")

    def work(run: runs.Run) -> dict:
        run.emit("status", text=status)
        return ingest.embed_missing(
            progress=lambda done, total, _: run.emit("progress", done=done, total=total, text=""),
            run_id=run.id, should_stop=lambda: run.cancelled)

    return _start(request, "embed", work)
