"""The answering agent: a plain tool loop over llm.py (no framework).

One answer is one run (runs.py), started by start():

1. The user's question is stored, and a run starts in a worker thread (answer()).
2. The guard (guard.py) judges the question in parallel with the first request to the chat
   model. The model's text is held back until the guard allowed the question; a blocked
   question ends the run ("blocked" event) and is removed from the conversation.
3. The chat model reads the system prompt (prompts.SYSTEM_PROMPT: rules, answer language,
   corpora, the project dossier, the project input, the work product, the passages found so
   far), the last messages of the conversation and the question, and calls tools:
   - search_documentation(query): library.search over the switched-on corpora (for a project,
     minus the documents its dossier excluded as not applicable); numbered passages. At most
     `max_searches` per answer: after that the tool refuses and the model answers.
   - read_section(node_id): all passages of one section of a document's tree, in order.
   - read_passages(numbers): passages found earlier in the conversation, again.
     Reads (read_section, read_passages) are capped at READS_PER_SEARCH × max_searches.
   - calculate(description, expression, inputs, result_unit): arithmetic by calculator.py,
     each input from a regulation tied to a passage found in this conversation.
   - write_document(title, content): the work product next to the chat.
   - get_document_template(name): the sections of a typical document (templates.toml).
   - draw_decision_diagram(title, steps): a flowchart (diagrams.py).
   The loop ends when the model answers without calling a tool, or after
   settings.MAX_AGENT_ROUNDS requests (an error: the model is looping). Before every further
   request the visitor's spending is checked: at the limit, the answer stops (the text so far
   is kept, marked "limit").
   Tool arguments are checked; a wrong one gives the model an error text as the tool result,
   never a failed answer. Each tool returns a text for the model (English) and a translated
   text for the search steps the visitor sees.
4. The answer is stored with its steps (search-steps view), sources and settings; the agent's
   part of the workspace (sources, work product, diagrams) is merged into the stored one, so
   project input uploaded meanwhile is kept. Questions that never got an answer (the server
   restarted) are left out of the history sent to the model.

Events written to the run (followed by the page over SSE): stage (flow diagram), tool_call,
tool_result, delta (answer text, streamed), usage, blocked, done {message_id}; a failure is
written by runs.py ("failed"), after the question was removed so it can be asked again.
Every paid request (guard, chat rounds, query embeddings) is written with costs.record().
Cancel (runs.cancel) stops between steps; the text so far is stored, marked as stopped.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict

from rulebook import (calculator, conversations, costs, diagrams, dossier, flow, guard, i18n, library, llm, prompts,
                      runs, settings, templates)
from rulebook.app_settings import load as load_app_settings
from rulebook.conversations import Workspace
from rulebook.llm import Usage

_guard_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="guard")
READS_PER_SEARCH = 2  # read_section + read_passages calls allowed per answer = this × max_searches.
MAX_PASSAGES_PER_READ = 20  # Passages read_passages returns in one call.


def _int(value) -> int | None:
    """A model's argument as a whole number (5, 5.0, "5"), else None."""
    if isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else None


def _numbers(value) -> list[int]:
    """A model's list of passage numbers ([1, 4], 5, "1, 4", ["[2]"]) as ints, each once."""
    items = value if isinstance(value, list) else [value]
    out: list[int] = []
    for item in items:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            found = [_int(item)]
        elif isinstance(item, str):
            found = [int(n) for n in re.findall(r"\d+", item)]
        else:
            found = []
        out += [n for n in found if n is not None and n not in out]
    return out


def _function(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}}


def tools(available_templates: list[templates.Template]) -> list[dict]:
    """The tool definitions given to the model (OpenAI format)."""
    return [
        _function(
            "search_documentation",
            "Search the library of building regulations (keyword and meaning). Returns numbered passages "
            "with document, section and page. Write the query in the documents' language (Spanish for "
            "national rules, Catalan for Catalan rules).",
            {"query": {"type": "string", "description": "A self-contained search query."}},
            ["query"],
        ),
        _function(
            "read_section",
            "Read a whole section of a document (all its passages, numbered, in order), by its node id. "
            "Does not count as a search.",
            {"node_id": {"type": "integer", "description": "Node id of the section, e.g. from the dossier."}},
            ["node_id"],
        ),
        _function(
            "read_passages",
            "Read again the full text of passages found earlier in this conversation, by number.",
            {"numbers": {"type": "array", "items": {"type": "integer"}, "description": "Passage numbers, e.g. [1, 4]."}},
            ["numbers"],
        ),
        _function(
            "calculate",
            "Compute a value (ramp length, occupancy, exit width ...). Use it for every calculation. Values "
            "from regulations must come from passages found in this conversation, with their number.",
            {
                "description": {"type": "string", "description": "What is computed."},
                "expression": {"type": "string", "description": "Formula with the input names, e.g. 'height / slope'. "
                               "Allowed: numbers, + - * / ** %, brackets, min, max, round, ceil, floor, sqrt, abs."},
                "inputs": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string"},
                    "value": {"type": "number", "description": "Plain number (6 % is 0.06)."},
                    "unit": {"type": "string"},
                    "passage": {"type": ["integer", "null"], "description": "Number [n] of the passage the value comes "
                                "from; empty only for values the user gave or results of earlier calculations."},
                }, "required": ["name", "value"]}},
                "result_unit": {"type": "string"},
            },
            ["description", "expression", "inputs"],
        ),
        _function(
            "write_document",
            "Create or replace the work product shown next to the chat (always the complete document).",
            {"title": {"type": "string"}, "content": {"type": "string", "description": "Markdown, without the title, with [n] citations."}},
            ["title", "content"],
        ),
        _function(
            "get_document_template",
            "Get the sections of a document template before writing such a document with write_document.\n\n"
            "Available templates:\n" + templates.catalogue(available_templates),
            {"name": {"type": "string", "description": "Id of the template."}},
            ["name"],
        ),
        _function(
            "draw_decision_diagram",
            "Draw a decision diagram (flowchart) of how a requirement is determined, shown next to the chat. "
            "A diagram with the title of an existing one replaces it.",
            {
                "title": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object", "properties": {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": list(diagrams.KINDS)},
                    "text": {"type": "string", "description": "Short text with [n] citations."},
                    "next": {"type": "array", "items": {"type": "object", "properties": {
                        "to": {"type": "string"}, "label": {"type": "string"}}, "required": ["to"]}},
                }, "required": ["id", "kind", "text"]}},
            },
            ["title", "steps"],
        ),
    ]


def validate_question(question: str) -> str | None:
    """An i18n key saying what is wrong with the question, or None."""
    if not question.strip():
        return "ask.question_empty"
    if len(question) > settings.MAX_QUESTION_LENGTH:
        return "ask.question_too_long"
    return None


def location(source: dict, corpus_names: dict[str, str]) -> str:
    """'[3] Title (file.pdf), section "…", page 12 (corpus)' — where a passage is, for the model
    (English; shown_location() is the visitor's version)."""
    section = f', section "{source["section"]}"' if source.get("section") else ""
    page = f", page {source['page']}" if source.get("page") else ""
    corpus = corpus_names.get(source.get("corpus_id", ""), source.get("corpus_id", ""))
    kind = " [commentary, not binding]" if source.get("kind") == "commentary" else ""
    return f"[{source['number']}] {source.get('title') or source.get('file_name')} ({source.get('file_name')}){section}{page} ({corpus}){kind}"


def shown_location(source: dict, corpus_names: dict[str, str], lang: str) -> str:
    """'[3] Title, section, p. 12 (corpus)' in the visitor's language, for the search steps."""
    parts = [f"[{source['number']}] {source.get('title') or source.get('file_name')}"]
    if source.get("section"):
        parts.append(source["section"])
    if source.get("page"):
        parts.append(i18n.t("ask.page", lang, page=source["page"]))
    corpus = corpus_names.get(source.get("corpus_id", ""), source.get("corpus_id", ""))
    kind = f", {i18n.t('ask.commentary', lang)}" if source.get("kind") == "commentary" else ""
    return ", ".join(parts) + f" ({corpus}{kind})"


def system_prompt(workspace: Workspace, corpora: list, active_ids: list[str], max_searches: int,
                  lang: str, project_id: int | None) -> str:
    """The system prompt filled with the state of this conversation."""
    def bullets(selected) -> str:
        return "\n".join(f"- {c.name}: {c.description}" for c in selected) or prompts.NONE

    names = {c.id: c.name for c in corpora}
    context = dossier.context(project_id, lang) if project_id else ""
    return prompts.SYSTEM_PROMPT.format(
        language=i18n.language_name(lang),
        active_corpora=bullets([c for c in corpora if c.id in active_ids]),
        inactive_corpora=bullets([c for c in corpora if c.id not in active_ids]),
        max_searches=max_searches,
        dossier=context or prompts.NO_DOSSIER,
        project_input=workspace.project_input() or prompts.NONE,
        document=f"Title: {workspace.document_title}\n\n{workspace.document}" if workspace.document else prompts.NONE_YET,
        diagrams="\n".join(f"- {d['title']}" for d in workspace.diagrams) or prompts.NONE_YET,
        sources="\n".join(location(s, names) for s in workspace.sources_by_number()) or prompts.NONE_YET,
    )


def _brief(source: dict) -> dict:
    """A source without its text (for the steps and live events)."""
    return {k: v for k, v in source.items() if k != "text"}


class Answer:
    """The state of one answer while the tool loop runs."""

    def __init__(self, run: runs.Run, conversation: dict, question: str, history: list[dict], lang: str) -> None:
        self.run = run
        self.conversation = conversation
        self.question = question
        self.history = history
        self.lang = lang
        self.workspace: Workspace = conversation["workspace"]
        self.corpora = library.corpora()
        self.settings = conversations.checked_settings(conversation["settings"], [c.id for c in self.corpora])
        self.corpus_names = {c.id: c.label(lang) for c in self.corpora}
        self.templates = templates.load()
        self.searches = 0
        self.reads = 0
        self.changed: set[str] = set()  # parts of the workspace the agent changed: document, diagrams
        self._scope: list[str] | None | bool = False  # documents to search (False = not computed yet)
        self.steps: list[dict] = []
        self.sources: dict[int, dict] = {}  # number → source, passages of this answer

    # --- Costs ---

    def record(self, usage: Usage) -> None:
        cost = costs.record(usage, owner_id=self.run.owner_id, session_id=self.run.session_id, account="user",
                            run_id=self.run.id, conversation_id=self.conversation["id"],
                            project_id=self.conversation["project_id"])
        self.run.emit("usage", model=usage.model, input_tokens=usage.input_tokens,
                      output_tokens=usage.output_tokens, cost=cost)

    # --- Tools ---
    # Each returns (text for the model, passages found, text shown in the search steps).

    def t(self, key: str, **values) -> str:
        return i18n.t(key, self.lang, **values)

    def _register(self, hit: dict) -> dict:
        source = self.workspace.add_source(hit)
        self.sources[source["number"]] = source
        return source

    def _passages_text(self, found: list[dict]) -> str:
        return "\n\n".join(f"{location(s, self.corpus_names)}\n{s['text']}" for s in found)

    def _documents_to_search(self) -> list[str] | None:
        """For a project with a dossier: the documents of the switched-on corpora minus those the
        dossier excluded (not applicable). Documents added after the analysis and corpora outside
        the project's scope are searched too. None = no exclusions (search the corpora)."""
        if self._scope is False:
            project_id = self.conversation["project_id"]
            excluded = {doc for doc, d in dossier.decisions(project_id).items()
                        if d.get("verdict") == "not_applicable"} if project_id else set()
            self._scope = ([d["id"] for d in library.documents(self.settings["corpora"]) if d["id"] not in excluded]
                           if excluded else None)
        return self._scope

    def search_documentation(self, query="", **_) -> tuple[str, list[dict], str]:
        limit = self.settings["max_searches"]
        if self.searches >= limit:
            return prompts.SEARCH_LIMIT_REACHED.format(limit=limit), [], self.t("ask.step_search_limit", limit=limit)
        if not self.settings["corpora"]:
            return prompts.NO_CORPORA, [], self.t("ask.step_no_corpora")
        query = str(query or "").strip()
        if not query:
            return prompts.TOOL_ARGUMENTS.format(problem="empty query"), [], self.t("ask.step_tool_failed")
        document_ids = self._documents_to_search()
        if document_ids == []:
            return prompts.ALL_EXCLUDED, [], self.t("ask.step_all_excluded")
        self.searches += 1
        hits, usages = library.search(query, self.settings["corpora"], hybrid=self.settings["hybrid"],
                                      k=self.settings["top_k"], document_ids=document_ids)
        for usage in usages:
            self.record(usage)
        if not hits:
            return prompts.NO_RESULTS, [], self.t("ask.step_no_results")
        found = [self._register(asdict(hit)) for hit in hits]
        return self._passages_text(found), found, ""

    def _read_refused(self) -> tuple[str, list, str] | None:
        """The answer of a read tool once the reads of this answer are used up, else None (counts it)."""
        limit = self.settings["max_searches"] * READS_PER_SEARCH
        if self.reads >= limit:
            return prompts.READ_LIMIT_REACHED.format(limit=limit), [], self.t("ask.step_read_limit", limit=limit)
        self.reads += 1
        return None

    def read_section(self, node_id=None, **_) -> tuple[str, list[dict], str]:
        refused = self._read_refused()
        if refused:
            return refused
        number = _int(node_id)
        section = library.section_text(number) if number is not None else None
        if not section or not section.get("node"):
            return prompts.UNKNOWN_SECTION.format(node_id=node_id), [], self.t("ask.step_unknown_section")
        found, size = [], 0
        for passage_id in section.get("passage_ids", []):
            passage = library.passage(passage_id)
            if passage is None:
                continue
            size += len(passage["text"])
            if size > settings.MAX_SECTION_CHARS:
                break
            found.append(self._register(passage))
        node = section["node"]
        heading = " › ".join(node.get("path") or [node.get("title", "")])
        text = f"Section: {heading}\n\n" + self._passages_text(found)
        if section.get("truncated") or size > settings.MAX_SECTION_CHARS:
            text += "\n\n" + prompts.SECTION_CUT
        return text, found, "" if found else self.t("ask.step_section_empty")

    def read_passages(self, numbers=None, **_) -> tuple[str, list[dict], str]:
        refused = self._read_refused()
        if refused:
            return refused
        numbers = _numbers(numbers)[:MAX_PASSAGES_PER_READ]
        found = self.workspace.sources_by_number(numbers)
        for source in found:
            self.sources[source["number"]] = source
        text = self._passages_text(found)
        unknown = sorted(set(numbers) - {s["number"] for s in found})
        if unknown:
            text += "\n\n" + prompts.UNKNOWN_PASSAGES.format(numbers=", ".join(map(str, unknown)) or "-")
        elif not numbers:
            text = prompts.TOOL_ARGUMENTS.format(problem="no passage numbers")
        shown = "" if found else self.t("ask.step_unknown_passages", numbers=", ".join(map(str, unknown)) or "-")
        return text.strip(), found, shown

    def calculate(self, description="", expression="", inputs=None, result_unit="", **_) -> tuple[str, list, str]:
        given = []
        try:
            for item in inputs if isinstance(inputs, list) else []:
                passage = item.get("passage")
                number = _int(passage) if passage not in (None, "") else None
                if passage not in (None, "") and number is None:
                    raise ValueError(passage)
                given.append({"name": str(item["name"]), "value": float(item["value"]), "unit": str(item.get("unit") or ""),
                              "passage": number})
        except (KeyError, TypeError, ValueError, AttributeError):
            return (prompts.CALCULATION_FAILED.format(problem="Every input needs a name, a numeric value and, if any, "
                                                      "a passage number."), [], self.t("ask.step_not_calculated"))
        known = {s["number"]: s for s in self.workspace.sources_by_number()}
        unknown = sorted({g["passage"] for g in given if g["passage"] is not None and g["passage"] not in known})
        if unknown:
            numbers = ", ".join(map(str, unknown))
            return (prompts.CALCULATION_UNKNOWN_PASSAGES.format(numbers=numbers), [],
                    self.t("ask.step_not_calculated") + " " + self.t("ask.step_unknown_passages", numbers=numbers))
        try:
            result = calculator.evaluate(str(expression), {g["name"]: g["value"] for g in given})
        except calculator.CalculationError as error:
            return prompts.CALCULATION_FAILED.format(problem=error), [], self.t("ask.step_not_calculated")
        head = f"{description}: `{expression}` = **{calculator.format_number(result)} {result_unit}**".rstrip()
        lines, shown = [head], [head]
        for g in given:
            value = f"{calculator.format_number(g['value'])} {g['unit']}".rstrip()
            source = known.get(g["passage"])
            lines.append(f"- {g['name']} = {value}, "
                         + (location(source, self.corpus_names) if source else prompts.CALCULATION_GIVEN))
            shown.append(f"- {g['name']} = {value}, "
                         + (shown_location(source, self.corpus_names, self.lang) if source else self.t("ask.calculation_given")))
        return "\n".join(lines), [], "\n".join(shown)

    def write_document(self, title="", content="", **_) -> tuple[str, list, str]:
        content = content if isinstance(content, str) else ""
        if not content.strip():
            return prompts.TOOL_ARGUMENTS.format(problem="empty content"), [], self.t("ask.step_tool_failed")
        if len(content) > settings.MAX_DOCUMENT_CHARS:
            return (prompts.DOCUMENT_TOO_LONG.format(limit=settings.MAX_DOCUMENT_CHARS), [],
                    self.t("ask.step_document_too_long"))
        self.workspace.document_title = str(title or "").strip()[:120] or self.t("ask.untitled_document")
        self.workspace.document = content.strip()
        self.changed.add("document")
        return prompts.DOCUMENT_SAVED, [], self.t("ask.step_document_saved")

    def get_document_template(self, name="", **_) -> tuple[str, list, str]:
        by_id = {t.id: t for t in self.templates}
        template = by_id.get(str(name).strip())
        if template is None:
            return (prompts.TEMPLATE_UNKNOWN.format(name=name, ids=", ".join(by_id)), [],
                    self.t("ask.step_template_unknown"))
        return templates.outline(template), [], self.t("ask.step_template", name=template.label(self.lang))

    def draw_decision_diagram(self, title="", steps=None, **_) -> tuple[str, list, str]:
        clean = diagrams.normalise(steps)
        problem = diagrams.check(clean)
        if problem:
            return prompts.DIAGRAM_NOT_SAVED.format(problem=problem), [], self.t("ask.step_diagram_not_saved")
        self.workspace.set_diagram(str(title or ""), clean, default_title=self.t("ask.untitled_diagram"))
        self.changed.add("diagrams")
        return prompts.DIAGRAM_SAVED, [], self.t("ask.step_diagram_saved")

    TOOL_NAMES = ("search_documentation", "read_section", "read_passages", "calculate", "write_document",
                  "get_document_template", "draw_decision_diagram")

    def call_tool(self, call: llm.ToolCall) -> str:
        """Run one tool call, record it as two steps and two events; return the text for the model.

        Wrong arguments never fail the answer: the model gets an error text as the tool result."""
        args = call.arguments if isinstance(call.arguments, dict) else {}
        try:
            summary = self._summary(call.name, args)
        except Exception:  # noqa: BLE001 — a summary is only a label
            summary = json.dumps(args, ensure_ascii=False, default=str)[:200]
        self.steps.append({"kind": "tool_call", "tool": call.name, "text": summary})
        self.run.emit("tool_call", tool=call.name, text=summary)
        self.run.emit("stage", stage=flow.TOOL_STAGES.get(call.name, "tools"))
        if call.name not in self.TOOL_NAMES:
            text, found, shown = prompts.UNKNOWN_TOOL.format(name=call.name), [], self.t("ask.step_tool_failed")
        elif "_raw" in args:
            text, found, shown = prompts.TOOL_ARGUMENTS.format(problem="not valid JSON"), [], self.t("ask.step_tool_failed")
        else:
            try:
                text, found, shown = getattr(self, call.name)(**args)
            except (TypeError, ValueError, KeyError, AttributeError) as error:  # arguments of the wrong shape
                text, found, shown = prompts.TOOL_ARGUMENTS.format(problem=error), [], self.t("ask.step_tool_failed")
        sources = [_brief(s) for s in found]
        self.steps.append({"kind": "tool_result", "tool": call.name, "text": shown, "sources": sources})
        self.run.emit("tool_result", tool=call.name, text=shown,
                      sources=[{"number": s["number"], "passage_id": s["passage_id"], "file_name": s.get("file_name"),
                                "title": s.get("title"), "page": s.get("page")} for s in sources])
        self.run.emit("stage", stage="model")
        return text

    @staticmethod
    def _summary(name: str, args: dict) -> str:
        if name == "read_passages":
            return ", ".join(f"[{n}]" for n in _numbers(args.get("numbers")))
        if name == "read_section":
            number = _int(args.get("node_id"))
            node = library.node(number) if number is not None else None
            return " › ".join(node.get("path") or [node["title"]]) if node else str(args.get("node_id", ""))
        return str(args.get("query") or args.get("title") or args.get("name") or args.get("description")
                   or json.dumps(args, ensure_ascii=False, default=str))[:200]

    # --- The loop ---

    def run_loop(self) -> dict:
        """Ask the model until it answers; returns {"text", "stopped", "blocked", "reason"}."""
        use_guard = load_app_settings()["guard"]
        verdict: Future | None = _guard_pool.submit(guard.check, self.question, self.history, self.lang) if use_guard else None
        gate = {"open": verdict is None, "held": []}

        def release() -> None:
            gate["open"] = True
            if gate["held"] and not self.run.cancelled:
                self.run.delta("".join(gate["held"]))
            gate["held"].clear()

        def on_delta(text: str) -> None:
            if self.run.cancelled:
                return
            if not gate["open"]:
                # The guard may already have allowed the question while the model writes.
                if verdict is not None and verdict.done() and verdict.exception() is None and verdict.result().allowed:
                    release()
                else:
                    gate["held"].append(text)
                    return
            self.run.delta(text)

        self.run.emit("stage", stage="guard" if use_guard else "model")
        system = system_prompt(self.workspace, self.corpora, self.settings["corpora"], self.settings["max_searches"],
                               self.lang, self.conversation["project_id"])
        messages = ([{"role": "system", "content": system}]
                    + self.history[-settings.MAX_HISTORY_MESSAGES:]
                    + [{"role": "user", "content": self.question}])
        definitions = tools(self.templates)
        partial = ""  # the latest text the model wrote, kept if the answer must stop
        for round_number in range(settings.MAX_AGENT_ROUNDS):
            if round_number and self.over_limit():
                return {"text": partial, "blocked": False, "stopped": True, "limit": True}
            try:
                reply = llm.get().chat(self.settings["model"], messages, tools=definitions, on_delta=on_delta)
            except Exception:
                if verdict is not None:
                    self._finish_guard(verdict)  # record its cost before failing
                raise
            self.record(reply.usage)
            if verdict is not None:
                result = self._finish_guard(verdict)
                verdict = None
                if not result.allowed:
                    return {"text": "", "blocked": True, "reason": result.reason, "stopped": False}
                self.run.emit("stage", stage="model")
                release()
            partial = reply.text or partial
            if self.run.cancelled:
                return {"text": partial, "blocked": False, "stopped": True}
            if not reply.tool_calls:
                self.run.emit("stage", stage="answer")
                return {"text": reply.text, "blocked": False, "stopped": False}
            messages.append(reply.message)
            for call in reply.tool_calls:
                result_text = self.call_tool(call) if not self.run.cancelled else "Cancelled by the user."
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result_text})
            if self.run.cancelled:
                return {"text": partial, "blocked": False, "stopped": True}
        raise RuntimeError(f"The model did not finish its answer within {settings.MAX_AGENT_ROUNDS} requests.")

    def over_limit(self) -> bool:
        """Has the visitor spent their limit (checked between the rounds of the loop)?"""
        spent = costs.spent(self.run.owner_id, self.run.session_id)
        return spent >= load_app_settings()["spending_limit"]

    def _finish_guard(self, verdict: Future) -> guard.Verdict:
        result = verdict.result()  # raises if the guard failed: fail closed
        self.record(result.usage)
        return result


def answer(run: runs.Run, conversation_id: int, question_id: int, lang: str) -> dict:
    """Work function of an answer run (see the module docstring). Returns the done payload."""
    conversation = conversations.get(conversation_id)
    earlier = [m for m in conversations.messages(conversation_id) if m["id"] < question_id]
    question = next(m["content"] for m in conversations.messages(conversation_id) if m["id"] == question_id)
    history = [{"role": m["role"], "content": m["content"]} for m in conversations.answered(earlier)]
    state = Answer(run, conversation, question, history, lang)
    try:
        result = state.run_loop()
    except Exception:
        conversations.delete_message(question_id)  # so the question can be asked again
        raise
    if result["blocked"]:
        conversations.delete_message(question_id)  # a blocked question is not part of the conversation
        reason = result["reason"]
        text = i18n.t("ask.guard_blocked", lang, reason=reason) if reason else i18n.t("ask.guard_no_verdict", lang)
        run.emit("blocked", text=text)
        return {"blocked": True, "text": text}

    # Merge the agent's part of the workspace (sources, and the work product and diagrams if it
    # changed them) into the stored one: project input uploaded meanwhile is kept.
    def merge(current: Workspace) -> None:
        current.sources = {**current.sources, **state.workspace.sources}
        if "document" in state.changed:
            current.document, current.document_title = state.workspace.document, state.workspace.document_title
        if "diagrams" in state.changed:
            current.diagrams = state.workspace.diagrams
    conversations.update_workspace(conversation_id, merge)

    used = {**state.settings, "guard": load_app_settings()["guard"], "lang": lang}
    if result["stopped"]:
        used["stopped"] = True
    if result.get("limit"):
        used["limit"] = True
    text = result["text"] or ("" if result["stopped"] else i18n.t("ask.no_answer", lang))
    message_id = conversations.add_message(
        conversation_id, "assistant", text, steps=state.steps,
        sources=sorted(state.sources.values(), key=lambda s: s["number"]), used_settings=used, run_id=run.id,
    )
    return {"message_id": message_id}


def start(conversation_id: int, question: str, lang: str, owner_id: int | None, session_id: str | None,
          wait: bool = False) -> str:
    """Store the question and start the run that answers it. Returns the run id.

    Raises runs.Busy (and stores nothing) if an answer is still being written in this conversation.
    """
    conversation = conversations.get(conversation_id)
    question_id = conversations.add_message(conversation_id, "user", question.strip())
    try:
        return runs.start(
            "answer", lambda run: answer(run, conversation_id, question_id, lang),
            owner_id=owner_id, session_id=session_id if owner_id is None else None,
            project_id=conversation["project_id"], conversation_id=conversation_id, wait=wait,
        )
    except runs.Busy:
        conversations.delete_message(question_id)
        raise
