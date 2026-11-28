"""The calculator (calculator.py) and the calculate tool of the agent. Offline."""

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.messages import AIMessage

from fakes import FakeGuardModel
from scanya_ae_afa_updated0209_2_5 import agent, calculator
from scanya_ae_afa_updated0209_2_5.retrieval import Hit
from scanya_ae_afa_updated0209_2_5.workspace import Workspace
from test_backbone import FakeToolCallingModel

RAMP_RULE = "Las rampas tendrán una pendiente del 10 % como máximo cuando su longitud sea menor que 3 m, del 8 % cuando sea menor que 6 m y del 6 % en el resto de los casos."


def test_evaluate_formulas_with_names_and_functions():
    assert calculator.evaluate("height / slope", {"height": 1, "slope": 0.06}) == pytest.approx(16.6667, abs=1e-4)
    assert calculator.evaluate("max(0.8, ceil(p / 200 * 10) / 10)", {"p": 250}) == pytest.approx(1.3)
    assert calculator.evaluate("-a ** 2 + sqrt(16) % 3", {"a": 2}) == pytest.approx(-3)


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("__import__('os').system('dir')", "not allowed"),
        ("height.real", "not allowed"),
        ("width * 2", "Unknown name 'width'"),
        ("1 / 0", "cannot be computed"),
        ("10 ** 1000", "Exponents larger"),
        ("sqrt(-1)", "cannot be computed"),
        ("(-8) ** 0.5", "cannot be computed"),  # A complex number.
        ("1 +", "not a valid expression"),
        ("x" * 400, "longer than"),
    ],
)
def test_evaluate_refuses_what_is_not_plain_arithmetic(expression, message):
    with pytest.raises(calculator.CalculationError, match=message):
        calculator.evaluate(expression, {"height": 1})


def test_format_number():
    assert calculator.format_number(16.666666) == "16.6667"
    assert calculator.format_number(3.0) == "3"
    assert calculator.format_number(-0.00001) == "0"


def _workspace_with_ramp_rule() -> Workspace:
    workspace = Workspace()
    hit = Hit("c1", "d1", "DB-SUA.pdf", "cte", "4.3.1 Pendiente", 12, RAMP_RULE, 1.0, 1, 1)
    workspace.add_source(hit)  # Passage [1].
    return workspace


def _calculate(workspace: Workspace, **args) -> str:
    tool = agent._make_calculator_tool(workspace, {"cte": "CTE"})
    return tool.invoke({"description": "Ramp length", "expression": "height / slope", "result_unit": "m", **args})


def test_tool_names_the_source_of_every_input():
    inputs = [
        {"name": "height", "value": 1, "unit": "m"},
        {"name": "slope", "value": 0.06, "passage": 1},
    ]
    text = _calculate(_workspace_with_ramp_rule(), inputs=inputs)
    assert text.startswith("Ramp length: `height / slope` = **16.6667 m**")
    assert "- height = 1 m, given (not from a passage)" in text
    assert '- slope = 0.06, [1] DB-SUA.pdf, section "4.3.1 Pendiente", page 12 (CTE)' in text


def test_tool_refuses_a_passage_that_was_not_found():
    inputs = [{"name": "height", "value": 1}, {"name": "slope", "value": 0.06, "passage": 7}]
    text = _calculate(_workspace_with_ramp_rule(), inputs=inputs)
    assert text.startswith("Not calculated: no passage with these numbers in this conversation: 7.")


def test_tool_tells_the_model_what_is_wrong_with_the_formula():
    text = _calculate(_workspace_with_ramp_rule(), inputs=[{"name": "height", "value": 1}])
    assert text.startswith("Not calculated: Unknown name 'slope'")


def test_agent_calculates_with_a_value_from_a_passage():
    workspace = _workspace_with_ramp_rule()
    call = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "calculate",
                "args": {
                    "description": "Ramp length for a rise of 1 m",
                    "expression": "height / slope",
                    "inputs": [{"name": "height", "value": 1, "unit": "m"}, {"name": "slope", "value": 0.06, "passage": 1}],
                    "result_unit": "m",
                },
                "id": "c1",
            }
        ],
    )
    events = list(
        agent.answer_question(
            "How long is a ramp to go 1 m high?",
            history=[],
            workspace=workspace,
            active_category_ids=[],
            chat_model=FakeToolCallingModel(messages=iter([call, AIMessage(content="16.67 m [1].")])),
            guard_model=FakeGuardModel(),
            embeddings=DeterministicFakeEmbedding(size=8),
        )
    )
    assert [event.kind for event in events] == ["tool_call", "tool_result", "answer"]
    assert events[0].tool == "calculate" and events[0].text == "Ramp length for a rise of 1 m"
    assert "**16.6667 m**" in events[1].text
