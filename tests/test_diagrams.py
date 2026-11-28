"""Tests of the decision diagrams (diagrams.py) and of the tool that draws them (agent.py). Offline."""

from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from fakes import FakeGuardModel
from scanya_ae_afa_updated0209_2_5 import agent, diagrams, flow_diagram
from scanya_ae_afa_updated0209_2_5.workspace import Workspace

STEPS = [
    {"id": "start", "kind": "start", "text": "Floor area of the storey", "next": [{"to": "use", "label": ""}]},
    {
        "id": "use",
        "kind": "question",
        "text": "Use of the building?",
        "next": [{"to": "occ", "label": "residential"}, {"to": "end", "label": "other"}],
    },
    {"id": "occ", "kind": "step", "text": 'Occupancy P = area / 20 m² per person [1] ("density")', "next": [{"to": "end"}]},
    # "end" is a reserved word in Mermaid: the diagram uses its own ids, so it does no harm.
    {"id": "end", "kind": "result", "text": "Exit width ≥ P / 200 > 0,80 m [2]", "next": []},
]


def test_a_valid_diagram_passes_the_check():
    assert diagrams.check(STEPS) is None


def test_the_check_tells_the_model_what_is_wrong():
    assert "no steps" in diagrams.check([])
    assert "do not exist: nowhere" in diagrams.check([{**STEPS[0], "next": [{"to": "nowhere"}]}])
    assert "more than once: use" in diagrams.check(STEPS + [STEPS[1]])
    assert "unknown kind" in diagrams.check([{**STEPS[0], "kind": "cloud", "next": []}])
    assert "longer than" in diagrams.check([{**STEPS[0], "text": "x" * (diagrams.MAX_TEXT + 1), "next": []}])
    too_many = [{"id": f"s{index}", "kind": "step", "text": "x", "next": []} for index in range(diagrams.MAX_STEPS + 1)]
    assert "at most" in diagrams.check(too_many)


def test_mermaid_text_has_shapes_arrows_and_escaped_labels():
    text = diagrams.to_mermaid(STEPS)
    lines = text.splitlines()
    assert lines[0] == "flowchart TD"
    assert '    n1(["Floor area of the storey"])' in lines  # start
    assert '    n2{"Use of the building?"}' in lines  # question
    assert '    n3["Occupancy P = area / 20 m² per person [1] (#quot;density#quot;)"]' in lines  # step
    assert '    n4("Exit width ≥ P / 200 #gt; 0,80 m [2]")' in lines  # result
    assert '    n2 -->|"residential"| n3' in lines and "    n1 --> n2" in lines
    assert "    class n2 question" in lines
    assert not any(line.split()[0] in ("start", "use", "occ", "end") for line in lines[1:])  # Only our own ids.


def test_html_page_cannot_be_ended_by_the_text():
    page = diagrams.html_page(diagrams.to_mermaid([{"id": "a", "kind": "step", "text": "</script><b>x</b>", "next": []}]))
    assert page.count("</script>") == 1  # Only the page's own.
    assert diagrams.MERMAID_URL in page


class FakeToolCallingModel(GenericFakeChatModel):
    """Fake chat model that replays prepared messages. Tools are accepted and ignored."""

    def bind_tools(self, tools, **kwargs):
        return self


def _draw(workspace, steps, title="Escape routes"):
    call = AIMessage(content="", tool_calls=[{"name": "draw_decision_diagram", "args": {"title": title, "steps": steps}, "id": "d1"}])
    return list(
        agent.answer_question(
            "Draw how the exit width is found.",
            history=[],
            workspace=workspace,
            active_category_ids=[],
            chat_model=FakeToolCallingModel(messages=iter([call, AIMessage(content="Drawn.")])),
            guard_model=FakeGuardModel(),
            embeddings=DeterministicFakeEmbedding(size=8),
        )
    )


def test_the_agent_draws_a_diagram_into_the_workspace():
    workspace = Workspace()
    events = _draw(workspace, STEPS)
    assert [event.kind for event in events] == ["tool_call", "tool_result", "answer"]
    assert events[0].tool == "draw_decision_diagram" and events[0].text == "Escape routes"
    assert events[1].text.startswith("The diagram was saved")
    assert len(workspace.diagrams) == 1 and workspace.diagrams[0]["title"] == "Escape routes"
    assert [step["id"] for step in workspace.diagrams[0]["steps"]] == ["start", "use", "occ", "end"]
    assert workspace.diagrams[0]["steps"][2]["next"] == [{"to": "end", "label": ""}]  # Plain dicts, with defaults.
    # Drawing is a work-product step of the flow diagram.
    assert flow_diagram.next_stage("model", "tool_call", "draw_decision_diagram") == "tools"


def test_a_wrong_diagram_is_not_saved_and_the_model_is_told_why():
    workspace = Workspace()
    events = _draw(workspace, [{**STEPS[0], "next": [{"to": "nowhere"}]}])
    assert events[1].text.startswith("Not saved:") and "nowhere" in events[1].text
    assert workspace.diagrams == []


def test_a_diagram_with_the_same_title_replaces_the_old_one_and_is_listed_in_the_prompt():
    workspace = Workspace()
    workspace.set_diagram("Escape routes", STEPS[3:])
    workspace.set_diagram("Stairs", STEPS[3:])
    workspace.set_diagram("Escape routes", STEPS)
    assert [diagram["title"] for diagram in workspace.diagrams] == ["Stairs", "Escape routes"]
    assert workspace.diagrams[-1]["steps"] == STEPS
    prompt = agent._system_prompt(workspace, [], [])
    assert "Decision diagrams drawn so far:\n- Stairs\n- Escape routes" in prompt


def test_conversations_saved_before_the_diagrams_still_open():
    assert Workspace(**{"document_title": "", "document": "", "sources": {}}).diagrams == []
