"""Document templates (templates.py) and the get_document_template tool of the agent."""

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.messages import AIMessage

from fakes import FakeGuardModel
from test_backbone import FakeToolCallingModel
from scanya_ae_afa_updated0209_2_5 import agent, flow_diagram, settings, templates
from scanya_ae_afa_updated0209_2_5.workspace import Workspace


def test_templates_file_is_valid():
    """The real templates.toml: the expected documents, each with sections."""
    available = templates.load_templates()
    ids = {template.id for template in available}
    assert {"permit_request_email", "budget_proposal", "construction_service_request", "documentation_delivery"} <= ids
    assert all(len(template.sections) >= 3 for template in available)


def test_invalid_templates_file_is_rejected(tmp_path, monkeypatch):
    file = tmp_path / "templates.toml"
    file.write_text('[[template]]\nid = "Bad Id"\nname = "x"\nsections = [{ title = "A" }]\n', encoding="utf-8")
    monkeypatch.setattr(settings, "TEMPLATES_FILE", file)
    with pytest.raises(ValueError, match="Invalid template id"):
        templates.load_templates()


def test_tool_lists_the_templates_and_returns_the_sections():
    tool = agent._make_template_tool(templates.load_templates())
    assert "permit_request_email" in tool.description  # The model sees the list.
    text = tool.invoke({"name": "budget_proposal"})
    assert text.startswith("Template: Budget proposal to a customer")
    assert "1. Customer and project:" in text


def test_tool_answers_an_unknown_template_with_the_available_ids():
    tool = agent._make_template_tool(templates.load_templates())
    text = tool.invoke({"name": "poem"})
    assert "No template with the id 'poem'" in text and "budget_proposal" in text


def test_agent_gets_a_template_then_writes_the_document():
    workspace = Workspace()
    template_call = AIMessage(
        content="", tool_calls=[{"name": "get_document_template", "args": {"name": "permit_request_email"}, "id": "t1"}]
    )
    write_call = AIMessage(
        content="", tool_calls=[{"name": "write_document", "args": {"title": "Permit request", "content": "## Subject\n\n..."}, "id": "w1"}]
    )
    events = list(
        agent.answer_question(
            "Write an email asking for a building permit.",
            history=[],
            workspace=workspace,
            active_category_ids=[],
            chat_model=FakeToolCallingModel(messages=iter([template_call, write_call, AIMessage(content="Done.")])),
            guard_model=FakeGuardModel(),
            embeddings=DeterministicFakeEmbedding(size=8),
        )
    )
    assert [event.kind for event in events] == ["tool_call", "tool_result", "tool_call", "tool_result", "answer"]
    assert events[0].tool == "get_document_template" and events[0].text == "permit_request_email"
    assert "Applicable regulations" in events[1].text
    assert workspace.document_title == "Permit request"
    assert flow_diagram.next_stage("model", "tool_call", "get_document_template") == "tools"
