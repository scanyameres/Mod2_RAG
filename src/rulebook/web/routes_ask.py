"""Pages of the Ask area: the chat (main screen), its settings and workspace, history, export.

- GET  /, /ask[?project=<id>]      a new conversation (created with the first question or upload)
- POST /ask                        first question: creates the conversation, starts the answer,
                                   then sends the browser to /c/{id} (HX-Redirect), which follows it
- GET  /c/{id}                     a conversation; re-attaches to an answer still running
- POST /c/{id}/messages            next question: htmx fragment (question + live answer)
- POST /c/{id}/settings            knobs and corpus toggles of the conversation (on change)
- POST /ask/input                  project input (files, notes); creates the conversation if needed
- POST /c/{id}/files/remove        remove one project file
- GET  /c/{id}/export.{md|csv|json|pdf}, /c/{id}/document.{md|pdf}, /c/{id}/diagrams/{n}.mmd
- GET  /history; POST /c/{id}/delete

The answer itself runs in agent.py; this module only reads forms, checks access and draws.
"""

import html
import re
from urllib.parse import quote

import markdown
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup

from rulebook import agent, app_settings, conversations, costs, diagrams, dossier, export, flow, library, runs, settings
from rulebook.web.common import Visitor, format_number, read_note, read_visitor, render, signed_note, templates

router = APIRouter()

EXAMPLES = ("ask.example_1", "ask.example_2", "ask.example_3", "ask.example_4")
EXPORT_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
    "pdf": "application/pdf",
}


# --- Rendering helpers (registered in the template engine) ---

_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_LINK = re.compile(r'<a href="([^"]*)"')
_IMAGE = re.compile(r"<img\b[^>]*>")
# Same-site paths, but not "//host" or "/\\host" (browsers read both as another host).
_SAFE_URL = re.compile(r"^(https?://|mailto:|/(?![/\\])|#)", re.I)
_TAG = re.compile(r"(<[^>]*>)")  # splits HTML into text and tags


def _safe_links(body: str) -> str:
    """Neutralise what Markdown can turn into active HTML even from escaped text: links to
    javascript:/data: URLs (or anything but http(s), mailto, same-site paths and anchors) and
    images (which would load from any host). External links open in a new tab."""
    def link(match: re.Match) -> str:
        url = re.sub(r"[\t\n\r]", "", html.unescape(match.group(1))).strip()  # browsers drop these too
        if not _SAFE_URL.match(url):
            return '<a href="#"'
        extra = ' target="_blank" rel="noopener noreferrer"' if url.lower().startswith("http") else ""
        return f'<a href="{match.group(1)}"{extra}'
    return _IMAGE.sub("", _LINK.sub(link, body))


def _markdown_without_html(text: str) -> str:
    """Markdown to HTML with raw HTML turned off: tags in the text come out escaped, once
    (also inside code spans), so `<b>` shows as <b> and never becomes markup."""
    converter = markdown.Markdown(extensions=["tables", "sane_lists"])
    converter.preprocessors.deregister("html_block")
    converter.inlinePatterns.deregister("html")
    return converter.convert(text or "")


def render_markdown(text: str, passage_ids: dict | None = None) -> Markup:
    """The model's Markdown as HTML; "[3]" becomes a button that opens passage 3 in the drawer
    (only in text, never inside a tag such as a link's address)."""
    body = _safe_links(_markdown_without_html(text))
    ids = {int(k): v for k, v in (passage_ids or {}).items()}

    def cite(match: re.Match) -> str:
        parts = []
        for number in map(int, re.findall(r"\d+", match.group(1))):
            if number in ids:
                parts.append(f'<button type="button" class="cite" hx-get="/source/{ids[number]}" '
                             f'hx-target="#drawer">{number}</button>')
            else:
                parts.append(f"[{number}]")
        return "".join(parts)

    parts = _TAG.split(body)  # even indexes: text between tags
    return Markup("".join(_CITATION.sub(cite, part) if i % 2 == 0 else part for i, part in enumerate(parts)))


templates.env.globals["md"] = render_markdown
templates.env.globals["answer_estimate"] = costs.answer_estimate  # "≈ $0.008 per answer" next to each model
templates.env.filters["cited_numbers"] = conversations.citation_numbers


def _settings_line(visitor: Visitor, used: dict, names: dict[str, str]) -> str:
    """One line describing the settings an answer was made with."""
    off = [name for corpus_id, name in names.items() if corpus_id not in (used.get("corpora") or [])]
    parts = [
        (used.get("model") or "").split("/")[-1],
        visitor.t("ask.hybrid_state_on") if used.get("hybrid") else visitor.t("ask.hybrid_state_off"),
        visitor.t("ask.top_k_line", count=used.get("top_k", "")),
        visitor.t("ask.searches_line", count=used.get("max_searches", "")),
        visitor.t("ask.corpora_off_line", names=", ".join(off)) if off else visitor.t("ask.corpora_all_line"),
    ]
    return " · ".join(parts)


# --- Access ---

def _own(request: Request, conversation_id: int) -> tuple[Visitor, dict]:
    """The visitor and the conversation, or 404 if it does not exist or is not theirs."""
    visitor = read_visitor(request)
    conversation = conversations.get(conversation_id)
    if not visitor.owns(conversation):
        raise HTTPException(404, visitor.t("common.not_found"))
    return visitor, conversation


def _project(visitor: Visitor, project_id: int | None) -> dict | None:
    """The project if it exists and is the visitor's, else None."""
    if not project_id:
        return None
    project = dossier.project(project_id)
    return project if visitor.owns(project) else None


# --- Forms ---

def _form_settings(form, corpus_ids: list[str]) -> dict:
    """The knobs of a submitted form, checked (the form always carries them, see ask_page.html)."""
    values = {
        "model": form.get("model"),
        "top_k": form.get("top_k"),
        "max_searches": form.get("max_searches"),
        "hybrid": form.get("hybrid") == "on",
        "corpora": [c for c in form.getlist("corpora") if c in corpus_ids],
    }
    return conversations.checked_settings(values, corpus_ids)  # none switched on stays none (the page warns)


def _notice(request: Request, key: str, **values) -> HTMLResponse:
    """A warning shown above the question field (htmx retargets the response there)."""
    response = render(request, "ask_notice.html", text=read_visitor(request).t(key, **values))
    response.headers["HX-Retarget"] = "#ask-notice"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


def _refuse(request: Request, visitor: Visitor, question: str, corpora: list[str]) -> HTMLResponse | None:
    """A notice if the question cannot be answered (invalid, spending limit, no corpus switched
    on), else None."""
    problem = agent.validate_question(question)
    if problem:
        return _notice(request, problem, length=format_number(len(question), visitor.lang),
                       max=format_number(settings.MAX_QUESTION_LENGTH, visitor.lang))
    if visitor.spent() >= visitor.limit():
        return _notice(request, "common.limit_reached", limit=costs.format_usd(visitor.limit()))
    if not corpora:
        return _notice(request, "ask.no_corpora")
    return None


# --- Pages ---

@router.get("/")
def home():
    return RedirectResponse("/ask", status_code=303)


def _page(request: Request, conversation: dict | None, project: dict | None, prefill: str = "") -> HTMLResponse:
    """Draw the Ask page for a conversation (None = new)."""
    visitor = read_visitor(request)
    corpora = library.corpora()
    corpus_ids = [c.id for c in corpora]
    names = {c.id: c.label(visitor.lang) for c in corpora}
    if conversation:
        current = conversations.checked_settings(conversation["settings"], corpus_ids)
        workspace = conversation["workspace"]
        messages = conversations.messages(conversation["id"])
        run_id = conversations.active_run(conversation["id"])
        usage = conversations.usage(conversation["id"])
        run_costs = conversations.run_costs(conversation["id"])
    else:
        current = conversations.checked_settings(None, corpus_ids)
        if project and project.get("jurisdiction") and not conversations.default_settings()["corpora"]:
            current["corpora"] = [c.id for c in library.corpora_for(project["jurisdiction"])] or corpus_ids
        workspace, messages, run_id, usage, run_costs = conversations.Workspace(), [], None, [], {}
    if run_id and messages and messages[-1]["role"] == "user":
        live_question = messages.pop()["content"]  # drawn with the live answer
    else:
        live_question, run_id = "", None
    # Questions that got no answer (the server restarted while answering): shown with a notice,
    # left out of the history the model gets (agent.answer).
    kept = {m["id"] for m in conversations.answered(messages)}
    unanswered = {m["id"] for m in messages if m["id"] not in kept}
    guard_on = app_settings.load()["guard"]
    spent, limit = visitor.spent(), visitor.limit()
    return render(
        request, "ask_page.html",
        conversation=conversation, project=project, messages=messages, workspace=workspace,
        passage_ids=workspace.passage_ids(), settings=current, corpora=corpora,
        corpus_names=names,
        settings_line=lambda used: _settings_line(visitor, used, names),
        models=settings.CHAT_MODELS, top_k_max=settings.TOP_K_MAX, searches_max=settings.MAX_SEARCHES_MAX,
        run_id=run_id, live_question=live_question, unanswered=unanswered, usage=usage, run_costs=run_costs,
        chat_cost=sum(u["cost"] or 0 for u in usage),
        chat_tokens=sum((u["input_tokens"] or 0) + (u["output_tokens"] or 0) for u in usage),
        unpriced=sum(u["unpriced"] or 0 for u in usage),
        spent=spent, limit=limit, over_limit=spent >= limit, guard_on=guard_on,
        flow_nodes=flow.nodes(visitor.lang, guard_on),
        message_flow=lambda m: _message_flow(visitor.lang, m, guard_on),
        stage_labels=flow.stage_labels(visitor.lang), examples=EXAMPLES,
        mermaid=[diagrams.to_mermaid(d["steps"]) for d in workspace.diagrams], mermaid_url=diagrams.MERMAID_URL,
        max_question=settings.MAX_QUESTION_LENGTH, allowed=",".join(settings.ALLOWED_EXTENSIONS),
        input_cut=workspace.project_input_is_cut(), max_input=format_number(settings.MAX_PROJECT_INPUT_CHARS, visitor.lang),
        max_notes=conversations.MAX_NOTES_CHARS, max_files=conversations.MAX_PROJECT_FILES,
        prefill=prefill, tab=request.query_params.get("tab", "document"), problem=read_note(request.query_params.get("problem", "")),
    )


def _message_flow(lang: str, message: dict, guard_on: bool) -> dict:
    """The flow diagram of a finished answer: which boxes worked, and how often."""
    guard_used = message["settings"].get("guard", guard_on)
    done, counts = flow.of_steps(message["steps"], guard_used)
    return flow.nodes(lang, guard_used, done=done, counts=counts)


@router.get("/ask", response_class=HTMLResponse)
def new_conversation(request: Request, project: int | None = None, q: str = ""):
    """A new conversation (bound to a project if given); `q` pre-fills the question box."""
    visitor = read_visitor(request)
    found = _project(visitor, project)
    if project and found is None:
        raise HTTPException(404, visitor.t("common.not_found"))
    return _page(request, None, found, prefill=q[: settings.MAX_QUESTION_LENGTH])


@router.get("/c/{conversation_id}", response_class=HTMLResponse)
def show_conversation(request: Request, conversation_id: int):
    visitor, conversation = _own(request, conversation_id)
    return _page(request, conversation, _project(visitor, conversation["project_id"]))


@router.post("/ask")
async def ask_new(request: Request):
    """First question of a new conversation."""
    visitor = read_visitor(request)
    form = await request.form()
    question = str(form.get("question") or "")
    corpus_ids = [c.id for c in library.corpora()]
    chosen = _form_settings(form, corpus_ids) if form.get("model") else conversations.default_settings()
    refused = _refuse(request, visitor, question, conversations.checked_settings(chosen, corpus_ids)["corpora"])
    if refused:
        return refused
    project_id = str(form.get("project_id") or "")
    project = _project(visitor, int(project_id)) if project_id.isdigit() else None
    conversation_id = conversations.create(visitor.user_id, visitor.session_id, project["id"] if project else None,
                                           chosen)
    try:
        agent.start(conversation_id, question, visitor.lang, visitor.user_id, visitor.session_id)
    except runs.Busy:  # cannot happen for a new conversation; handled like the next question
        return _notice(request, "ask.still_answering")
    return Response(status_code=204, headers={"HX-Redirect": f"/c/{conversation_id}"})


@router.post("/c/{conversation_id}/messages", response_class=HTMLResponse)
async def ask_next(request: Request, conversation_id: int):
    """Next question: returns the question and the live answer, which follows the run."""
    visitor, conversation = _own(request, conversation_id)
    form = await request.form()
    question = str(form.get("question") or "")
    corpus_ids = [c.id for c in library.corpora()]
    chosen = _form_settings(form, corpus_ids) if form.get("model") else None
    current = chosen or conversations.checked_settings(conversation["settings"], corpus_ids)
    refused = _refuse(request, visitor, question, current["corpora"])
    if refused:
        return refused
    if chosen:
        conversations.save_settings(conversation_id, chosen)
    try:  # one answer at a time per conversation (atomic in runs.start; nothing is stored if busy)
        run_id = agent.start(conversation_id, question, visitor.lang, visitor.user_id, visitor.session_id)
    except runs.Busy:
        return _notice(request, "ask.still_answering")
    return render(request, "ask_live.html", live_question=question.strip(), run_id=run_id,
                  conversation_id=conversation_id, stage_labels=flow.stage_labels(visitor.lang))


@router.post("/c/{conversation_id}/settings")
async def save_settings(request: Request, conversation_id: int):
    _own(request, conversation_id)
    form = await request.form()
    conversations.save_settings(conversation_id, _form_settings(form, [c.id for c in library.corpora()]))
    return Response(status_code=204)


# --- Project input ---

@router.post("/ask/input")
async def project_input(request: Request, files: list[UploadFile] = File(default=[]), notes: str | None = Form(None),
                        conversation_id: str = Form(""), project_id: str = Form("")):
    """Add uploaded files (text extracted) and/or save the notes; creates the conversation if needed.

    Caps: conversations.MAX_PROJECT_FILES files, MAX_NOTES_CHARS of notes, and
    settings.MAX_PROJECT_INPUT_CHARS of input in all (a file is cut to the room left). Only the
    project input is changed, in one transaction (an answer may be saving its sources meanwhile).
    """
    visitor = read_visitor(request)
    if conversation_id.isdigit():
        target = _own(request, int(conversation_id))[1]["id"]
    else:
        project = _project(visitor, int(project_id)) if project_id.isdigit() else None
        target = conversations.create(visitor.user_id, visitor.session_id, project["id"] if project else None)
    values = {"mb": settings.MAX_UPLOAD_MB, "types": ", ".join(settings.ALLOWED_EXTENSIONS),
              "count": conversations.MAX_PROJECT_FILES, "limit": format_number(settings.MAX_PROJECT_INPUT_CHARS, visitor.lang),
              "max": format_number(conversations.MAX_NOTES_CHARS, visitor.lang)}
    problems, texts = [], []
    for upload in files:
        if not upload.filename:
            continue
        if len(texts) >= conversations.MAX_PROJECT_FILES:  # do not even read the rest
            problems.append(f"{upload.filename}: {visitor.t('ask.upload_too_many', **values)}")
            continue
        try:
            texts.append((upload.filename, conversations.read_upload(upload.filename, await upload.read())))
        except conversations.UploadError as error:
            problems.append(f"{upload.filename}: {visitor.t(str(error), **values)}")
    new_notes = notes.strip() if notes is not None else None
    if new_notes and len(new_notes) > conversations.MAX_NOTES_CHARS:
        new_notes = new_notes[: conversations.MAX_NOTES_CHARS]
        problems.append(visitor.t("ask.notes_too_long", **values))

    def change(workspace: conversations.Workspace) -> list[tuple[str, str]]:
        if new_notes is not None:
            workspace.project_notes = new_notes
        refused = []
        for name, text in texts:
            used, problem = workspace.add_project_file(name, text)
            if problem:
                refused.append((used, problem))
        return refused

    for name, key in conversations.update_workspace(target, change) or []:
        problems.append(f"{name}: {visitor.t(key, **values)}")
    url = f"/c/{target}?tab=input"
    if problems:
        url += "&problem=" + quote(signed_note(" · ".join(problems)))  # signed: only our own texts show
    return RedirectResponse(url, status_code=303)


@router.post("/c/{conversation_id}/files/remove")
def remove_file(request: Request, conversation_id: int, name: str = Form(...)):
    _own(request, conversation_id)
    conversations.update_workspace(conversation_id, lambda workspace: workspace.project_files.pop(name, None))
    return RedirectResponse(f"/c/{conversation_id}?tab=input", status_code=303)


# --- Downloads ---

def _file_name(title: str, fallback: str) -> str:
    return re.sub(r"[^\w\- ]", "", title or "").strip().replace(" ", "_")[:60] or fallback


def _download(data: bytes | str, file_name: str, media_type: str) -> Response:
    return Response(data, media_type=media_type,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_name)}"})


@router.get("/c/{conversation_id}/export.{kind}")
def export_conversation(request: Request, conversation_id: int, kind: str):
    visitor, _ = _own(request, conversation_id)
    if kind not in EXPORT_TYPES:
        raise HTTPException(404, visitor.t("common.not_found"))
    bundle = conversations.bundle(conversation_id)
    makers = {"md": lambda: export.to_markdown(bundle, visitor.lang), "csv": lambda: export.to_csv(bundle),
              "json": lambda: export.to_json(bundle), "pdf": lambda: export.to_pdf(bundle, visitor.lang)}
    return _download(makers[kind](), f"{_file_name(bundle['title'], 'conversation')}.{kind}", EXPORT_TYPES[kind])


@router.get("/c/{conversation_id}/document.{kind}")
def download_document(request: Request, conversation_id: int, kind: str):
    visitor, conversation = _own(request, conversation_id)
    workspace = conversation["workspace"]
    if kind not in ("md", "pdf") or not workspace.document:
        raise HTTPException(404, visitor.t("common.not_found"))
    name = f"{_file_name(workspace.document_title, 'work_product')}.{kind}"
    if kind == "md":
        return _download(export.document_markdown(workspace, visitor.lang), name, EXPORT_TYPES["md"])
    return _download(export.document_pdf(workspace, visitor.lang), name, EXPORT_TYPES["pdf"])


@router.get("/c/{conversation_id}/diagrams/{index}.mmd")
def download_diagram(request: Request, conversation_id: int, index: int):
    visitor, conversation = _own(request, conversation_id)
    found = conversation["workspace"].diagrams
    if not 0 <= index < len(found):
        raise HTTPException(404, visitor.t("common.not_found"))
    return _download(diagrams.to_mermaid(found[index]["steps"]), f"{_file_name(found[index]['title'], 'diagram')}.mmd",
                     "text/plain; charset=utf-8")


# --- History ---

@router.get("/history", response_class=HTMLResponse)
def history(request: Request):
    visitor = read_visitor(request)
    rows = conversations.list_for(visitor.user_id, visitor.session_id)
    return render(request, "history.html", rows=rows, spent=visitor.spent(), limit=visitor.limit())


@router.post("/c/{conversation_id}/delete")
def delete_conversation(request: Request, conversation_id: int):
    _own(request, conversation_id)
    conversations.delete(conversation_id)
    if request.headers.get("HX-Request"):
        return HTMLResponse("")
    return RedirectResponse("/history", status_code=303)
