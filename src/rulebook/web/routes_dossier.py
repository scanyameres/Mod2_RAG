"""Pages of the dossier area: the project list, a project's dossier, what changed, the report.

- GET  /projects                    the visitor's projects, a form for a new one, the demo project
- POST /projects                    create a project (name, brief, location, files) and analyse it
- POST /projects/demo               open (copy) the demo project for this visitor
- GET  /p/{id}                      the dossier; follows the analysis run while it works
- POST /p/{id}/analyse              analyse again (facts kept as they are)
- GET  /p/{id}/facts/{key}/edit     inline form for one fact (htmx fragment)
- POST /p/{id}/facts/{key}          set / confirm a fact; re-triages if it changes the analysis
- POST /p/{id}/review               mark a section, the rest of a document, or decide a "to check"
                                    document; note (htmx answer: the document's card + progress)
- POST /p/{id}/check                check one regulation against the project's documents (paid run)
- GET  /p/{id}/changes              what changed
- GET  /p/{id}/report[.md|.pdf]     the report: printable page, Markdown, PDF
- GET  /p/{id}/edit                 change name and brief, add or remove files, delete the project
- POST /p/{id}/edit                 save; optionally read the facts again from the new brief / files
- POST /p/{id}/files/{fid}/remove   remove a file
- POST /p/{id}/delete               delete the project (its conversations stay)

Logic lives in dossier.py and dossier_report.py; this module only checks access and draws.
"""

from urllib.parse import quote, urlencode

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from rulebook import dossier, dossier_report, runs, settings
from rulebook.web.common import Visitor, read_visitor, render

router = APIRouter()

MAX_NAME = 120  # characters of a project name
MAX_BRIEF = 20_000  # characters of a brief (files carry the long documents)
MAX_FILES = 10  # files per project


def _own_project(request: Request, project_id: int) -> tuple[Visitor, dict]:
    """The visitor and the project, if the visitor owns it; 404 / 403 otherwise."""
    visitor = read_visitor(request)
    row = dossier.project(project_id)
    if row is None:
        raise HTTPException(404, visitor.t("common.not_found"))
    if not visitor.owns(row):
        raise HTTPException(403, visitor.t("common.not_yours"))
    return visitor, row


def _over_limit(visitor: Visitor) -> bool:
    return visitor.spent() >= visitor.limit()


def _start(project_id: int, visitor: Visitor, extract: bool) -> bool:
    """Start an analysis; False if one is already running (two would overwrite each other)."""
    try:
        dossier.start_analysis(project_id, visitor.lang, visitor.user_id, visitor.session_id, extract=extract)
        return True
    except runs.Busy:
        return False


def _redirect(request: Request, url: str) -> Response:
    """Redirect a normal form post (303) or an htmx request (HX-Redirect)."""
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


@router.get("/projects", response_class=HTMLResponse)
def projects_page(request: Request, error: str = ""):
    visitor = read_visitor(request)
    rows = dossier.projects_for(visitor.user_id, visitor.session_id)
    return render(request, "projects.html", projects=[{**r, "counts": dossier.view(r["id"])["counts"]} for r in rows],
                  jurisdictions=dossier.jurisdictions(visitor.lang), demo=dossier.demo_available(), error=error,
                  extensions=", ".join(settings.ALLOWED_EXTENSIONS), max_mb=settings.MAX_UPLOAD_MB)


@router.post("/projects")
async def create_project(request: Request, name: str = Form(...), brief: str = Form(""), jurisdiction: str = Form(...),
                         files: list[UploadFile] = File(default=[])):
    visitor = read_visitor(request)
    uploads = await _read_uploads(files)
    if uploads is None:
        return RedirectResponse("/projects?error=bad_file", status_code=303)
    allowed = {path for path, _ in dossier.jurisdictions(visitor.lang)}
    if not name.strip() or jurisdiction not in allowed or not (brief.strip() or uploads):
        return RedirectResponse("/projects?error=incomplete", status_code=303)
    if len(name) > MAX_NAME or len(brief) > MAX_BRIEF or len(uploads) > MAX_FILES:
        return RedirectResponse("/projects?error=too_long", status_code=303)
    if not brief.strip() and not any(dossier.file_text(n, d) for n, d in uploads):
        return RedirectResponse("/projects?error=no_text", status_code=303)  # e.g. only a scanned PDF
    project_id = dossier.create_project(visitor.user_id, visitor.session_id, name, brief, jurisdiction, uploads)
    if _over_limit(visitor):
        return RedirectResponse(f"/p/{project_id}?error=limit", status_code=303)
    _start(project_id, visitor, extract=True)
    return RedirectResponse(f"/p/{project_id}", status_code=303)


async def _read_uploads(files: list[UploadFile]) -> list[tuple[str, bytes]] | None:
    """(name, bytes) of the uploaded files; None if one has a wrong type or is too large."""
    uploads = []
    for upload in files:
        if not upload.filename:
            continue
        data = await upload.read()
        if not upload.filename.lower().endswith(settings.ALLOWED_EXTENSIONS) or len(data) > settings.MAX_UPLOAD_MB * 2**20:
            return None
        uploads.append((upload.filename, data))
    return uploads


@router.post("/projects/demo")
def open_demo(request: Request):
    visitor = read_visitor(request)
    if not dossier.demo_available():
        return RedirectResponse("/projects?error=no_demo", status_code=303)
    project_id = dossier.load_demo(visitor.user_id, visitor.session_id, visitor.lang)
    return RedirectResponse(f"/p/{project_id}", status_code=303)


def _check_context(project_id: int, documents: list[dict]) -> dict:
    """What the cards need to offer the automatic check: estimates, whether one runs, whether there is text."""
    return {"estimates": {d["id"]: dossier.check_estimate(project_id, d["id"]) for d in documents},
            "busy": bool(dossier.active_check(project_id) or dossier.active_run(project_id)),
            "has_source": bool(dossier.check_source(project_id)[0].strip())}


@router.get("/p/{project_id}", response_class=HTMLResponse)
def dossier_page(request: Request, project_id: int, error: str = "", open: str = ""):
    visitor, row = _own_project(request, project_id)
    location = dict(dossier.jurisdictions(visitor.lang)).get(row["jurisdiction"], row["jurisdiction"])
    v = dossier.view(project_id)
    reviewable = v["documents"]["applies"] + v["documents"]["check"]
    return render(request, "project.html", v=v, run_id=dossier.active_run(project_id),
                  check_run=dossier.active_check(project_id), checking=open,
                  last_run=dossier.last_run(project_id), n_changes=len(dossier.changes(project_id)), error=error,
                  location=location, **_check_context(project_id, reviewable))


@router.post("/p/{project_id}/check")
def check(request: Request, project_id: int, document_id: str = Form(...)):
    """Start the automatic check of one regulation; the page follows the run and reloads."""
    visitor, _ = _own_project(request, project_id)
    back = f"/p/{project_id}?" + urlencode({"open": document_id})
    if document_id not in dossier.decisions(project_id):
        raise HTTPException(404, visitor.t("common.not_found"))
    if not dossier.check_source(project_id)[0].strip():
        return RedirectResponse(back + "&error=no_source", status_code=303)
    if _over_limit(visitor):
        return RedirectResponse(back + "&error=limit", status_code=303)
    if dossier.active_run(project_id):
        return RedirectResponse(back + "&error=busy", status_code=303)
    try:
        dossier.start_check(project_id, document_id, visitor.lang, visitor.user_id, visitor.session_id)
    except runs.Busy:
        return RedirectResponse(back + "&error=busy", status_code=303)
    return RedirectResponse(back, status_code=303)


@router.post("/p/{project_id}/analyse")
def analyse_again(request: Request, project_id: int):
    visitor, _ = _own_project(request, project_id)
    if _over_limit(visitor):
        return _redirect(request, f"/p/{project_id}?error=limit")
    _start(project_id, visitor, extract=False)  # already running: the page follows that run
    return _redirect(request, f"/p/{project_id}")


@router.get("/p/{project_id}/facts/{key}/edit", response_class=HTMLResponse)
def edit_fact(request: Request, project_id: int, key: str):
    _own_project(request, project_id)
    if key not in dossier.FACT_KEYS:
        raise HTTPException(404)
    return render(request, "dossier_fact_edit.html", project_id=project_id, key=key, fact=dossier.facts(project_id)[key])


@router.post("/p/{project_id}/facts/{key}")
def save_fact(request: Request, project_id: int, key: str, value: str = Form("")):
    visitor, _ = _own_project(request, project_id)
    if key not in dossier.FACT_KEYS:
        raise HTTPException(404)
    if dossier.active_run(project_id):
        return _redirect(request, f"/p/{project_id}?error=busy")
    if _over_limit(visitor) and dossier.decisions(project_id):
        return _redirect(request, f"/p/{project_id}?error=limit")
    try:
        dossier.set_fact(project_id, key, value[:200], visitor.lang, visitor.user_id, visitor.session_id)
    except runs.Busy:  # an analysis started meanwhile
        return _redirect(request, f"/p/{project_id}?error=busy")
    return _redirect(request, f"/p/{project_id}")


@router.post("/p/{project_id}/review")
def review(request: Request, project_id: int, document_id: str = Form(...), node: str = Form(...),
           status: str | None = Form(None), note: str | None = Form(None)):
    """Mark one section (node = its id), every section still to review (node = "rest") or the
    document itself (node = 0: the user's call). Clicking a section's current mark again clears it."""
    visitor, _ = _own_project(request, project_id)
    try:
        if node == "accept":  # the check's suggestions, for the sections still to review
            marks = dossier.reviews(project_id)
            target = {"complies": "complies", "action": "action", "not_relevant": "not_relevant"}
            for (doc, node_id), c in dossier.checks(project_id).items():
                if (doc == document_id and c["suggestion"] in target
                        and not marks.get((doc, node_id), {}).get("status")
                        and node_id in (dossier.decisions(project_id).get(doc) or {}).get("sections", [])):
                    dossier.set_review(project_id, doc, node_id, target[c["suggestion"]])
        elif node == "rest":
            if status not in dossier.SECTION_STATUSES:
                raise ValueError(status)
            marks = dossier.reviews(project_id)
            for node_id in (dossier.decisions(project_id).get(document_id) or {}).get("sections", []):
                if not marks.get((document_id, node_id), {}).get("status"):
                    dossier.set_review(project_id, document_id, node_id, status)
        else:
            node_id = int(node)
            if node_id and status is not None:
                current = dossier.reviews(project_id).get((document_id, node_id), {}).get("status", "")
                status = "" if status == current else status
            dossier.set_review(project_id, document_id, node_id, status, note)
    except ValueError:
        raise HTTPException(400, visitor.t("common.not_found")) from None
    v = dossier.view(project_id)
    card = next((d for group in v["documents"].values() for d in group if d["id"] == document_id), None)
    if not request.headers.get("hx-request") or card is None:
        return RedirectResponse(f"/p/{project_id}" + (f"#{card['anchor']}" if card else ""), status_code=303)
    if card in v["documents"]["not_applicable"]:  # excluded by the user: it leaves the review list
        return Response(status_code=204, headers={"HX-Redirect": f"/p/{project_id}"})
    context = _check_context(project_id, [card])
    return render(request, "project_doc.html", p=v["project"], d=card, v=v, est=context["estimates"][document_id],
                  busy=context["busy"], has_source=context["has_source"])


@router.get("/p/{project_id}/changes", response_class=HTMLResponse)
def changes_page(request: Request, project_id: int):
    _, row = _own_project(request, project_id)
    return render(request, "project_changes.html", p=row, changes=dossier.changes(project_id),
                  run_id=dossier.active_run(project_id))


@router.get("/p/{project_id}/report", response_class=HTMLResponse)
def report_page(request: Request, project_id: int):
    visitor, row = _own_project(request, project_id)
    return render(request, "project_report.html", p=row, blocks=dossier_report.blocks(project_id, visitor.lang))


def _attachment(row: dict, ext: str) -> dict:
    """A download header that works for any name: ASCII fallback plus the UTF-8 name (RFC 6266)."""
    ascii_name = "".join(c if c.isascii() and c.isalnum() else "_" for c in row["name"]).strip("_") or "report"
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}.{ext}\"; "
                                   f"filename*=UTF-8''{quote(row['name'] + '.' + ext)}"}


@router.get("/p/{project_id}/report.md")
def report_markdown(request: Request, project_id: int):
    visitor, row = _own_project(request, project_id)
    return PlainTextResponse(dossier_report.markdown(project_id, visitor.lang), media_type="text/markdown; charset=utf-8",
                             headers=_attachment(row, "md"))


@router.get("/p/{project_id}/report.pdf")
def report_pdf(request: Request, project_id: int):
    visitor, row = _own_project(request, project_id)
    return Response(dossier_report.pdf(project_id, visitor.lang), media_type="application/pdf",
                    headers=_attachment(row, "pdf"))


# --- Editing and deleting a project ---

@router.get("/p/{project_id}/edit", response_class=HTMLResponse)
def edit_page(request: Request, project_id: int, error: str = "", empty: str = ""):
    _, row = _own_project(request, project_id)
    return render(request, "project_edit.html", p=row, files=dossier.project_files(project_id), error=error,
                  empty=[e for e in empty.split("|") if e], busy=bool(dossier.active_run(project_id)),
                  extensions=", ".join(settings.ALLOWED_EXTENSIONS), max_mb=settings.MAX_UPLOAD_MB)


@router.post("/p/{project_id}/edit")
async def save_project(request: Request, project_id: int, name: str = Form(""), brief: str = Form(""),
                       reread: str = Form(""), files: list[UploadFile] = File(default=[])):
    visitor, _ = _own_project(request, project_id)
    if dossier.active_run(project_id):
        return RedirectResponse(f"/p/{project_id}/edit?error=busy", status_code=303)
    uploads = await _read_uploads(files)
    if uploads is None:
        return RedirectResponse(f"/p/{project_id}/edit?error=bad_file", status_code=303)
    if not name.strip():
        return RedirectResponse(f"/p/{project_id}/edit?error=incomplete", status_code=303)
    if len(name) > MAX_NAME or len(brief) > MAX_BRIEF or len(dossier.project_files(project_id)) + len(uploads) > MAX_FILES:
        return RedirectResponse(f"/p/{project_id}/edit?error=too_long", status_code=303)
    dossier.update_project(project_id, name, brief)
    empty = dossier.add_files(project_id, uploads)
    if empty:  # stay on the page and say which files had no text
        query = urlencode({"error": "empty_files", "empty": "|".join(empty)})
        return RedirectResponse(f"/p/{project_id}/edit?{query}", status_code=303)
    if reread == "on":
        if _over_limit(visitor):
            return RedirectResponse(f"/p/{project_id}?error=limit", status_code=303)
        _start(project_id, visitor, extract=True)
    return RedirectResponse(f"/p/{project_id}", status_code=303)


@router.post("/p/{project_id}/files/{file_id}/remove")
def remove_file(request: Request, project_id: int, file_id: int):
    _own_project(request, project_id)
    dossier.remove_file(project_id, file_id)
    return RedirectResponse(f"/p/{project_id}/edit", status_code=303)


@router.post("/p/{project_id}/delete")
def delete_project(request: Request, project_id: int):
    _own_project(request, project_id)
    if dossier.active_run(project_id):
        return RedirectResponse(f"/p/{project_id}/edit?error=busy", status_code=303)
    dossier.delete_project(project_id)
    return RedirectResponse("/projects", status_code=303)
