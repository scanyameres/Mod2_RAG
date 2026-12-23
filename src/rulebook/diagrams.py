"""Decision diagrams: the thought process behind a requirement, as a flowchart.

The assistant draws them with the tool draw_decision_diagram (agent.py), e.g. "how is the
width of an escape route determined?": the questions to ask (use? number of occupants?), the
steps and calculations (occupancy = area / m² per person), and the results (the requirement,
with its [n] citation).

The model does not write diagram code. It describes the diagram as data, a list of steps:

    {"id": "use", "kind": "question", "text": "Use of the building?",
     "next": [{"to": "occ", "label": "residential"}, ...]}

kinds: "start" (what the process starts from), "question" (a decision), "step" (a task or a
calculation), "result" (a requirement or outcome). normalise() turns the model's arguments into
clean steps, check() tells the model what is wrong (unknown step, too many steps ...) so it can
correct itself, and to_mermaid() turns the steps into Mermaid text, which the browser draws with
the Mermaid library (static/ask.js). Building the text here, with our own node ids and escaped
labels, means a label like "end" or "P > 50" cannot break the diagram.
"""

# The Mermaid library, loaded by the browser (fixed version, so a new release cannot change the
# drawings unnoticed).
MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.esm.min.mjs"

KINDS = ("start", "question", "step", "result")
MAX_STEPS = 30  # Larger diagrams are unreadable in the output panel.
MAX_TEXT = 160  # Characters per label.

# Shape of each kind in Mermaid: (opening, closing).
_SHAPES = {"start": ('(["', '"])'), "question": ('{"', '"}'), "step": ('["', '"]'), "result": ('("', '")')}

# Colours of the kinds, close to the app's palette: questions in cobalt, results in green.
_STYLES = {
    "start": "fill:#eeeeee,stroke:#787878,color:#222",
    "question": "fill:#eef2ff,stroke:#1240e0,color:#222",
    "step": "fill:#ffffff,stroke:#787878,color:#222",
    "result": "fill:#e2f5ee,stroke:#0b6b4f,color:#222",
}


def normalise(steps) -> list[dict]:
    """The model's `steps` argument as a list of {id, kind, text, next: [{to, label}]} dicts.

    Anything that is not of that shape becomes empty strings, so check() can name the problem.
    """
    out = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        links = []
        for link in step.get("next") or []:
            if isinstance(link, dict):
                links.append({"to": str(link.get("to", "")), "label": str(link.get("label") or "")})
            elif isinstance(link, str):
                links.append({"to": link, "label": ""})
        out.append({"id": str(step.get("id", "")), "kind": str(step.get("kind", "")),
                    "text": str(step.get("text", "")), "next": links})
    return out


def check(steps: list[dict]) -> str | None:
    """What is wrong with the steps of a diagram (a message for the model), or None if nothing."""
    if not steps:
        return "The diagram has no steps."
    if len(steps) > MAX_STEPS:
        return f"The diagram has {len(steps)} steps; at most {MAX_STEPS} are allowed. Combine or leave out steps."
    ids = [step["id"] for step in steps]
    if any(not step_id for step_id in ids):
        return "Every step needs an id."
    duplicates = sorted({step_id for step_id in ids if ids.count(step_id) > 1})
    if duplicates:
        return f"These step ids are used more than once: {', '.join(duplicates)}."
    for step in steps:
        if step["kind"] not in KINDS:
            return f"Step {step['id']!r} has the unknown kind {step['kind']!r}; use one of {', '.join(KINDS)}."
        if not step["text"].strip():
            return f"Step {step['id']!r} has no text."
        if len(step["text"]) > MAX_TEXT:
            return f"The text of step {step['id']!r} is longer than {MAX_TEXT} characters. Shorten it."
        unknown = [link["to"] for link in step.get("next", []) if link["to"] not in ids]
        if unknown:
            return f"Step {step['id']!r} points to steps that do not exist: {', '.join(unknown)}."
    return None


def _label(text: str) -> str:
    """A text as a Mermaid label: one line, with the characters that end or break a label escaped."""
    text = " ".join(text.split())
    for character, code in (("#", "#35;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;")):
        text = text.replace(character, code)
    return text


def to_mermaid(steps: list[dict]) -> str:
    """The steps (checked with check()) as a Mermaid flowchart, top to bottom."""
    node = {step["id"]: f"n{index}" for index, step in enumerate(steps, start=1)}  # Our own ids.
    lines = ["flowchart TD"]
    for step in steps:
        opening, closing = _SHAPES[step["kind"]]
        lines.append(f"    {node[step['id']]}{opening}{_label(step['text'])}{closing}")
    for step in steps:
        for link in step.get("next", []):
            label = f'|"{_label(link["label"])}"|' if link.get("label", "").strip() else ""
            lines.append(f"    {node[step['id']]} -->{label} {node[link['to']]}")
    for kind, style in _STYLES.items():
        lines.append(f"    classDef {kind} {style}")
        members = [node[step["id"]] for step in steps if step["kind"] == kind]
        if members:
            lines.append(f"    class {','.join(members)} {kind}")
    return "\n".join(lines)
