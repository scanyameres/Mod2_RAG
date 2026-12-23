"""The flow diagram of how an answer is made:

    You → Guard → Model → Answer
                    ⇅
           Library      Tools

While an answer runs, agent.py emits a "stage" event whenever another box starts working
(next_stage() decides which); the page (static/ask.js) makes that box pulse and tints the
boxes already done. Under a finished answer, the same diagram shows which boxes worked and how
often (of_steps()), e.g. "Library ×3" for three searches.

This module only describes the boxes (nodes()); the template draws them. Texts come from
locales/<lang>/ask.toml: "ask.node_<stage>", "ask.node_<stage>_sub", "ask.stage_<stage>" (the
status line while it runs), and the help behind the "?" of the two tool boxes, which also lists
the document templates of templates.toml.
"""

from rulebook import i18n, templates

STAGES = ("you", "guard", "model", "answer", "search", "tools")
LABELLED = ("guard", "model", "search", "tools", "answer")  # stages with a status-line text

# Tool name (agent.TOOLS) → stage of the diagram.
TOOL_STAGES = {
    "search_documentation": "search",
    "read_passages": "search",
    "read_section": "search",
    "calculate": "tools",
    "write_document": "tools",
    "get_document_template": "tools",
    "draw_decision_diagram": "tools",
}


def next_stage(current: str, kind: str, tool: str = "") -> str:
    """The stage after an event of `kind` (blocked | answer | tool_call | tool_result | guard_done)."""
    if kind == "blocked":
        return "end"
    if kind == "answer":
        return "answer"
    if kind == "tool_call":
        return TOOL_STAGES.get(tool, "model")
    if kind in ("tool_result", "guard_done"):
        return "model"
    return current


def of_steps(steps: list[dict], guard_on: bool) -> tuple[set[str], dict[str, int]]:
    """For a finished answer: the stages that worked, and how often the two tool boxes ran."""
    done = {"you", "model", "answer"} | ({"guard"} if guard_on else set())
    counts: dict[str, int] = {}
    for step in steps:
        if step.get("kind") == "tool_call":
            stage = TOOL_STAGES.get(step.get("tool", ""), "tools")
            counts[stage] = counts.get(stage, 0) + 1
            done.add(stage)
    return done, counts


def help_text(stage: str, lang: str) -> dict:
    """The guide behind the "?" of a tool box: {"text", "items"} (items: template names)."""
    if stage == "search":
        return {"text": i18n.t("ask.help_search", lang), "items": []}
    return {
        "text": i18n.t("ask.help_tools", lang),
        "items": [template.label(lang) for template in templates.load()],
    }


def nodes(lang: str, guard_on: bool = True, active: str | None = None, done: set[str] = frozenset(),
          counts: dict[str, int] | None = None) -> dict[str, dict]:
    """Stage → {stage, title, sub, state ("active" | "done" | "off" | ""), count, help}."""
    counts = counts or {}
    out = {}
    for stage in STAGES:
        state = "active" if stage == active else "done" if stage in done else ""
        if stage == "guard" and not guard_on:
            state = "off"
        out[stage] = {
            "stage": stage,
            "title": i18n.t(f"ask.node_{stage}", lang),
            "sub": i18n.t(f"ask.node_{stage}_sub", lang),
            "state": state,
            "count": counts.get(stage, 0),
            "help": help_text(stage, lang) if stage in ("search", "tools") else None,
        }
    return out


def stage_labels(lang: str) -> dict[str, str]:
    """Stage → status-line text, for the page's script."""
    return {stage: i18n.t(f"ask.stage_{stage}", lang) for stage in LABELLED}
