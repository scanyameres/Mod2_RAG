"""Exports of a conversation and its work product; the pure modules of the Ask area
(diagrams, templates, flow, guard, citations, project-input upload)."""

import json

import pytest

from rulebook import conversations, diagrams, export, flow, guard, prompts, settings, templates
from rulebook.conversations import Workspace

SOURCE = {"number": 1, "passage_id": 11, "title": "DB SI", "file_name": "si.pdf", "section": "SI 3", "page": 47,
          "corpus_id": "cte", "text": "La anchura mínima será 1,00 m."}


def bundle() -> dict:
    workspace = Workspace(document_title="Checklist", document="- Width ≥ 1.00 m [1]", sources={"11": SOURCE})
    return {"id": 1, "title": "Stair width", "messages": [
        {"role": "user", "content": "How wide?", "sources": []},
        {"role": "assistant", "content": "At least 1.00 m [1].", "sources": [SOURCE]},
    ], "workspace": workspace.__dict__, "settings": {}, "usage": []}


def test_markdown_has_answers_references_and_work_product():
    text = export.to_markdown(bundle(), "ca")
    assert "# Conversa: Stair width" in text
    assert "- [1] DB SI, SI 3, pàg. 47" in text
    assert "# Checklist" in text and "Width ≥ 1.00 m" in text


def test_csv_and_json():
    rows = export.to_csv(bundle()).decode("utf-8-sig").splitlines()
    assert rows[0] == "number,role,text,references"
    assert "[1] DB SI, SI 3, p. 47" in rows[2]
    assert json.loads(export.to_json(bundle()))["title"] == "Stair width"


def test_pdfs():
    assert export.to_pdf(bundle(), "de").startswith(b"%PDF")
    workspace = Workspace.from_json(bundle()["workspace"])
    assert export.document_pdf(workspace, "en").startswith(b"%PDF")
    assert "## References" in export.document_markdown(workspace, "en")


def test_citation_numbers():
    assert conversations.citation_numbers("A [2] b [1, 3] c [2]") == [2, 1, 3]


def test_workspace_numbers_passages_once():
    workspace = Workspace()
    first = workspace.add_source({"passage_id": 5, "text": "a", "keyword_rank": 1})
    again = workspace.add_source({"passage_id": 5, "text": "a", "keyword_rank": 3})
    other = workspace.add_source({"passage_id": 9, "text": "b"})
    assert (first["number"], again["number"], other["number"]) == (1, 1, 2)
    assert workspace.sources["5"]["keyword_rank"] == 3
    assert Workspace.from_json(workspace.to_json()) == workspace


def test_read_upload():
    assert conversations.read_upload("a.md", "# Brief".encode()) == "# Brief"
    with pytest.raises(conversations.UploadError, match="upload_type"):
        conversations.read_upload("a.docx", b"x")
    with pytest.raises(conversations.UploadError, match="upload_empty"):
        conversations.read_upload("a.txt", b"  ")
    pdf = (settings.PROJECT_ROOT / "samples" / "project_office_terrassa.pdf").read_bytes()
    assert len(conversations.read_upload("brief.pdf", pdf)) > 100


# --- Diagrams ---

STEPS = [
    {"id": "use", "kind": "question", "text": "Use > 50 \"people\"?", "next": [{"to": "w", "label": "yes"}, "end"]},
    {"id": "w", "kind": "step", "text": "Width = P / 200 [1]"},
    {"id": "end", "kind": "result", "text": "Done"},
]


def test_diagram_to_mermaid_escapes_labels():
    steps = diagrams.normalise(STEPS)
    assert diagrams.check(steps) is None
    text = diagrams.to_mermaid(steps)
    assert text.startswith("flowchart TD")
    assert 'n1{"Use #gt; 50 #quot;people#quot;?"}' in text
    assert 'n1 -->|"yes"| n2' in text and "n1 --> n3" in text


@pytest.mark.parametrize(("steps", "message"), [
    ([], "no steps"),
    ([{"id": "a", "kind": "box", "text": "x"}], "unknown kind"),
    ([{"id": "a", "kind": "step", "text": "x", "next": [{"to": "b"}]}], "do not exist"),
    ([{"id": "a", "kind": "step", "text": "x"}, {"id": "a", "kind": "step", "text": "y"}], "more than once"),
    ([{"id": "a", "kind": "step", "text": "x" * 200}], "longer than"),
])
def test_diagram_check(steps, message):
    assert message in diagrams.check(diagrams.normalise(steps))


# --- Templates ---

def test_templates_file_is_valid():
    found = templates.load()
    assert {"permit_request_email", "compliance_report"} <= {t.id for t in found}
    email = next(t for t in found if t.id == "permit_request_email")
    assert email.label("ca").startswith("Correu")
    assert templates.outline(email).startswith("Template: Email requesting a building permit")
    assert "- permit_request_email:" in templates.catalogue(found)


# --- Flow diagram ---

def test_flow_stages():
    assert flow.next_stage("model", "tool_call", "search_documentation") == "search"
    assert flow.next_stage("search", "tool_result") == "model"
    assert flow.next_stage("model", "tool_call", "calculate") == "tools"
    assert flow.next_stage("guard", "blocked") == "end"
    done, counts = flow.of_steps([{"kind": "tool_call", "tool": "search_documentation"}, {"kind": "tool_result"},
                                  {"kind": "tool_call", "tool": "read_section"}, {"kind": "tool_call", "tool": "calculate"}], True)
    assert counts == {"search": 2, "tools": 1} and {"guard", "search", "tools"} <= done
    nodes = flow.nodes("ca", guard_on=False, done=done, counts=counts)
    assert nodes["guard"]["state"] == "off" and nodes["search"]["title"] == "Biblioteca"
    assert nodes["tools"]["help"]["items"]  # the template names


# --- Guard ---

def test_guard_verdicts(fake_llm):
    fake_llm.script = lambda m, msgs, tools: {"allowed": False, "reason": "Fora de l'àmbit."}
    verdict = guard.check("Recepta de pastís?", [{"role": "assistant", "content": "Earlier answer"}], "ca")
    assert not verdict.allowed and verdict.reason == "Fora de l'àmbit."
    sent = fake_llm.calls[0]["messages"]
    assert sent[0]["content"] == prompts.GUARD_SYSTEM_PROMPT
    assert "Earlier answer" in sent[1]["content"] and "Language of the reason: Catalan" in sent[1]["content"]
    fake_llm.script = lambda m, msgs, tools: "no json here"
    assert guard.check("x", []) .allowed is False  # fail closed
    fake_llm.script = lambda m, msgs, tools: {"allowed": True}
    assert guard.check("x", []).allowed is True
