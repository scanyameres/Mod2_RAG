"""The chat agent: a LangChain agent that answers a question by calling tools (no Streamlit code).

Flow of one answer (answer_question()):
0. The guard (guard.py) lets a small model check the question for prompt injection and
   scope. A blocked question ends here, with a "blocked" event and no request to the chat model.
1. The chat model reads the system prompt (rules, active document types, the user's project
   input, the current work product, the passages found so far), the conversation and the new
   question.
2. It calls tools as needed:
   - search_documentation(query): searches the active document types and returns numbered
     passages. The model writes the query itself, so "and for hotels?" becomes a full query.
   - read_passages(numbers): returns the text of passages found earlier in the conversation
     (the system prompt lists only their locations), so a follow-up question needs no new search.
   - calculate(description, expression, inputs, result_unit): computes a value
     (calculator.py); every input taken from a regulation names its passage number, which
     must be one found in this conversation.
   - write_document(title, content): creates or replaces the work product next to the chat.
   - get_document_template(name): returns the sections of a typical document (permit
     request, budget proposal ...; templates.toml), which the model then writes with
     write_document.
   - draw_decision_diagram(title, steps): draws a decision diagram (questions, steps,
     results) of how a requirement is determined (diagrams.py).
3. It writes the answer, citing the passage numbers.

Every request to the chat model (an answer needs one per tool round plus the final one) is
also reported with its token counts, so the page can add up the costs (pricing.py).

The model decides by itself whether to search, with which words, and how often: after
reading the passages of one search it may search again (other words, an article the passages
refer to) before it answers. Two limits:
- max_searches (Settings slider): after that many searches the search tool refuses and tells
  the model to answer with what it has; the answer still comes.
- settings.MAX_AGENT_STEPS: a safety net that stops the run with an error if the model loops.
The loop ends when the model answers without calling a tool.

The agent loop (model -> tool -> model ...) is LangChain's create_agent(). The tools are built
per answer because they are bound to the conversation's Workspace and settings. To add a tool,
write another _make_..._tool() function and put its result in the `tools` list.

Public: Event, answer_question(), validate_question().
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

from langchain.agents import create_agent
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from scanya_ae_afa_updated0209_2_5 import calculator, config, diagrams, guard, prompts, retrieval, settings, templates
from scanya_ae_afa_updated0209_2_5.categories import Category, load_categories
from scanya_ae_afa_updated0209_2_5.embeddings import get_embeddings
from scanya_ae_afa_updated0209_2_5.workspace import Workspace


@dataclass(frozen=True)
class Event:
    """One step of an answer, yielded by answer_question() so the UI can show progress.

    kind "tool_call":   the model calls tool `tool`; `text` is the search query or the
                        document title.
    kind "tool_result": the tool answered `text`; for a search, `sources` are the passages
                        it found, best first (dicts with the Hit fields plus "number").
    kind "answer":      `text` is the final answer.
    kind "blocked":     the guard did not pass the question on; `text` is its reason for the
                        user ("" if it gave no readable verdict). It is the last event: the
                        chat model is not called.
    kind "usage":       one request to the chat model was made, one to the guard model, or one
                        to the embedding model (the query of a search); `usage` has its "model", "input_tokens",
                        "output_tokens" and "reported_cost" (USD, from OpenRouter; None if not
                        reported). The keys match pricing.add_request().
    """

    kind: str
    text: str
    tool: str = ""
    sources: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def validate_question(question: str) -> str | None:
    """Return what is wrong with the question, else None.

    The problem is a key of translations.TEXTS, so the page can show it in the user's language:
    "question_empty", or "question_too_long" (with the values `length` and `max`).
    """
    if not question.strip():
        return "question_empty"
    if len(question) > settings.MAX_QUESTION_LENGTH:
        return "question_too_long"
    return None


def _location(source: dict, category_names: dict[str, str]) -> str:
    """One line saying where a passage is: '[3] file.pdf, section "4 Bäder › 4.2 Lüftung", page 12 (Fire safety)'."""
    section = f', section "{source["section"]}"' if source["section"] else ""
    page = f", page {source['page']}" if source["page"] else ""
    category = category_names.get(source["category"], source["category"])
    return f"[{source['number']}] {source['source']}{section}{page} ({category})"


def _make_search_tool(
    workspace: Workspace,
    active: list[Category],
    category_names: dict[str, str],
    hybrid: bool,
    top_k: int,
    max_searches: int,
    embeddings: Embeddings | None,
) -> BaseTool:
    """Build the search tool for one answer.

    It is bound to things the model must not choose itself: the active document types, the
    search mode, the number of passages per search, the number of searches allowed for this
    answer, and the workspace that numbers the passages.
    """
    searches_made = [0]  # A list, so the inner function can change it.

    @tool(response_format="content_and_artifact")
    def search_documentation(query: str) -> tuple[str, list[dict]]:
        """Search the knowledge base of building regulations and architecture documents.

        Finds passages by meaning and by exact words, so both descriptive queries
        ("minimum ceiling height in offices") and precise references ("Art. 6 Abs. 5",
        "DIN 4102-4") work. Returns numbered passages with their document, section and page.

        Args:
            query: What to look for, as a self-contained search query.
        """
        # The limit is checked here and not with the agent's step limit: that one stops the
        # run with an error, this one lets the model still write its answer.
        if searches_made[0] >= max_searches:
            return prompts.SEARCH_LIMIT_REACHED.format(limit=max_searches), []
        searches_made[0] += 1
        hits = retrieval.search(query, [category.id for category in active], hybrid, top_k, embeddings)
        if not hits:
            return prompts.NO_RESULTS, []
        sources = [workspace.add_source(hit) for hit in hits]
        passages = [f"{_location(source, category_names)}\n{source['text']}" for source in sources]
        # The text goes to the model; the list of sources goes to the UI (ToolMessage.artifact).
        return "\n\n".join(passages), sources

    return search_documentation


def _make_read_tool(workspace: Workspace, category_names: dict[str, str]) -> BaseTool:
    """Build the tool that gives the model the text of passages found earlier in the conversation.

    The system prompt lists only the location of those passages (number, document, section,
    page), to keep it short. For a follow-up question the model fetches the texts it needs by
    number: no new search, no embedding request, and exactly the passages it cited before.
    """

    @tool(response_format="content_and_artifact")
    def read_passages(numbers: list[int]) -> tuple[str, list[dict]]:
        """Read again the full text of passages found earlier in this conversation.

        Use it for follow-up questions about earlier answers, instead of searching again.

        Args:
            numbers: Passage numbers from the list of passages found so far, e.g. [1, 4].
        """
        sources = workspace.sources_by_number(numbers)
        texts = [f"{_location(source, category_names)}\n{source['text']}" for source in sources]
        unknown = sorted(set(numbers) - {source["number"] for source in sources})
        if unknown:
            texts.append(prompts.UNKNOWN_PASSAGES.format(numbers=", ".join(map(str, unknown))))
        return "\n\n".join(texts), sources

    return read_passages


def _make_document_tool(workspace: Workspace) -> BaseTool:
    """Build the tool that writes the work product into the conversation's workspace."""

    @tool
    def write_document(title: str, content: str) -> str:
        """Create or replace the work product that the user sees next to the chat.

        Use it when the user asks for a document (list of applicable rules, checklist,
        report, summary ...) or for a change to the existing one. Always pass the complete
        document, not only the changed part.

        Args:
            title: Short title of the document.
            content: The whole document in Markdown, without the title, with [n] citations.
        """
        if len(content) > settings.MAX_DOCUMENT_CHARS:
            return prompts.DOCUMENT_TOO_LONG.format(limit=settings.MAX_DOCUMENT_CHARS)
        workspace.document_title = title.strip()[:120] or "Untitled"
        workspace.document = content.strip()
        return prompts.DOCUMENT_SAVED

    return write_document


def _make_template_tool(available: list[templates.Template]) -> BaseTool:
    """Build the tool that gives the model the sections of a typical document (templates.toml)."""
    by_id = {template.id: template for template in available}

    @tool
    def get_document_template(name: str) -> str:
        """Get the sections of a document template, before writing such a document.

        Call it when the user asks for one of the documents listed below (an email, a
        proposal, a report ...). Then write the document with write_document, following the
        sections in their order, in the language of the user.

        Args:
            name: Id of the template, from the list below.
        """
        template = by_id.get(name.strip())
        if template is None:
            return prompts.TEMPLATE_UNKNOWN.format(name=name, ids=", ".join(by_id))
        return templates.outline(template)

    # The list of templates comes from templates.toml, so it is added to the description here.
    get_document_template.description += "\n\nAvailable templates:\n" + templates.template_list(available)
    return get_document_template


class CalculationInput(BaseModel):
    """A named value of a calculation (argument of calculate)."""

    name: str = Field(description="Name used in the expression, e.g. 'height' or 'slope'.")
    value: float = Field(description="The value, as a plain number (a slope of 6 % is 0.06).")
    unit: str = Field("", description="Unit of the value, e.g. 'm', 'm²', 'persons/m²'; empty if it has none.")
    passage: int | None = Field(
        None,
        description="Number [n] of the passage the value comes from. Required for every value taken "
        "from a regulation; leave it empty only for values given by the user (question or project "
        "input) or results of an earlier calculation.",
    )


def _make_calculator_tool(workspace: Workspace, category_names: dict[str, str]) -> BaseTool:
    """Build the tool that computes a value from inputs, each tied to its source.

    The arithmetic is done by calculator.evaluate(), never by the model. A passage number must
    be one found in this conversation, so a value said to come from the documents really does.
    """

    @tool
    def calculate(description: str, expression: str, inputs: list[CalculationInput], result_unit: str = "") -> str:
        """Compute a value, e.g. the length of a ramp, an occupancy or an exit width.

        Use it for every calculation instead of computing in your head. Search first: the
        values from regulations must come from passages found in this conversation, with
        their number.

        Args:
            description: What is computed, e.g. "Ramp length for a rise of 1 m".
            expression: Formula with the input names, e.g. "height / slope". Allowed: numbers,
                + - * / ** %, brackets, min, max, round, ceil, floor, sqrt, abs.
            inputs: Every name used in the expression, with its value and source.
            result_unit: Unit of the result, e.g. "m".
        """
        # LangChain passes the inputs as CalculationInput objects (plain dicts in some cases).
        given = [CalculationInput.model_validate(item) if isinstance(item, dict) else item for item in inputs]
        known = {source["number"]: source for source in workspace.sources_by_number()}
        unknown = sorted({item.passage for item in given if item.passage is not None and item.passage not in known})
        if unknown:
            return prompts.CALCULATION_UNKNOWN_PASSAGES.format(numbers=", ".join(map(str, unknown)))
        try:
            result = calculator.evaluate(expression, {item.name: item.value for item in given})
        except calculator.CalculationError as error:
            return prompts.CALCULATION_FAILED.format(problem=error)

        lines = [f"{description}: `{expression}` = **{calculator.format_number(result)} {result_unit}**".rstrip()]
        for item in given:
            value = f"{calculator.format_number(item.value)} {item.unit}".rstrip()
            origin = _location(known[item.passage], category_names) if item.passage is not None else prompts.CALCULATION_GIVEN
            lines.append(f"- {item.name} = {value}, {origin}")
        return "\n".join(lines)

    return calculate


class DiagramArrow(BaseModel):
    """An arrow of a decision diagram (argument of draw_decision_diagram)."""

    to: str = Field(description="Id of the step the arrow points to.")
    label: str = Field("", description="Text on the arrow, e.g. an answer of a question: 'yes', 'more than 50 persons'.")


class DiagramStep(BaseModel):
    """A step of a decision diagram (argument of draw_decision_diagram)."""

    id: str = Field(description="Short unique id, e.g. 'use' or 'width'.")
    kind: Literal["start", "question", "step", "result"] = Field(
        description="start: what the process starts from; question: a decision; step: a task or "
        "calculation; result: a requirement or outcome."
    )
    text: str = Field(description="Short text of the step, with [n] citations for rules and values.")
    next: list[DiagramArrow] = Field(default_factory=list, description="Arrows to the following steps.")


def _make_diagram_tool(workspace: Workspace) -> BaseTool:
    """Build the tool that draws a decision diagram into the conversation's workspace."""

    @tool
    def draw_decision_diagram(title: str, steps: list[DiagramStep]) -> str:
        """Draw a decision diagram (flowchart) that the user sees next to the chat.

        It shows the thought process behind a requirement: the questions to decide, the
        tasks and calculations, and the resulting requirements, with [n] citations. A diagram
        with the title of an existing one replaces it.

        Args:
            title: Short title of the diagram.
            steps: All steps of the diagram, the first one at the top.
        """
        # LangChain passes the steps as DiagramStep objects; stored as plain dicts.
        plain = [step.model_dump() if isinstance(step, BaseModel) else step for step in steps]
        problem = diagrams.check(plain)
        if problem:
            return prompts.DIAGRAM_NOT_SAVED.format(problem=problem)
        workspace.set_diagram(title, plain)
        return prompts.DIAGRAM_SAVED

    return draw_decision_diagram


def _system_prompt(
    workspace: Workspace,
    categories: list[Category],
    active_category_ids: list[str],
    max_searches: int = settings.MAX_SEARCHES,
) -> str:
    """Fill the system prompt with the state of this conversation."""

    def bullets(selected: list[Category]) -> str:
        return "\n".join(f"- {category.name}: {category.description}" for category in selected) or "- (none)"

    category_names = {category.id: category.name for category in categories}
    document = f"Title: {workspace.document_title}\n\n{workspace.document}" if workspace.document else prompts.NO_DOCUMENT
    sources = "\n".join(_location(source, category_names) for source in workspace.sources_by_number())
    return prompts.SYSTEM_PROMPT.format(
        active_categories=bullets([category for category in categories if category.id in active_category_ids]),
        inactive_categories=bullets([category for category in categories if category.id not in active_category_ids]),
        max_searches=max_searches,
        project_input=workspace.project_input() or prompts.NO_PROJECT_INPUT,
        document=document,
        diagrams="\n".join(
            f"- {diagram['title']}" for diagram in workspace.diagrams
        )
        or prompts.NO_DIAGRAMS,
        sources=sources or prompts.NO_SOURCES,
    )


def answer_question(
    question: str,
    history: list[dict],
    workspace: Workspace,
    active_category_ids: list[str],
    model_name: str = settings.CHAT_MODELS[0],
    hybrid: bool = True,
    top_k: int = settings.TOP_K,
    max_searches: int = settings.MAX_SEARCHES,
    use_guard: bool = True,
    language: str = "English",
    chat_model: BaseChatModel | None = None,
    embeddings: Embeddings | None = None,
    guard_model: BaseChatModel | None = None,
) -> Iterator[Event]:
    """Answer `question` and yield the steps as Events (tool calls, tool results, usage, the answer).

    Side effects on `workspace`: found passages are added to its sources, and write_document
    replaces its work product.

    Args:
        question: The user's new message (check it with validate_question() first).
        history: Earlier messages of the conversation, as {"role": "user" | "assistant",
            "content": str} dicts, oldest first.
        workspace: Project input, work product and sources of this conversation.
        active_category_ids: Document types switched on for this conversation.
        model_name: OpenRouter model id (one of settings.CHAT_MODELS).
        hybrid: True = vector + keyword search; False = vector search only.
        top_k: Passages the model gets per search.
        max_searches: Searches the model may make for this answer.
        use_guard: False skips the guard (the admin can switch it off, app_settings.py).
        language: Language of the interface, in English ("Catalan"), for the guard's reason.
            The answer itself is in the language of the question (prompts.SYSTEM_PROMPT).
        chat_model, embeddings, guard_model: Only for tests, to run without an API key.

    Raises:
        Whatever the model or embedding API raises (missing key, network, rate limit ...);
        the UI catches it and shows an error.
    """
    if use_guard:
        verdict = guard.check_question(question, history, guard_model, language)
        if verdict.usage:
            yield Event("usage", "", usage=verdict.usage)
        if not verdict.allowed:
            yield Event("blocked", verdict.reason)
            return

    categories = load_categories()
    category_names = {category.id: category.name for category in categories}
    active = [category for category in categories if category.id in active_category_ids]
    embeddings = embeddings or get_embeddings()  # One object per answer: it notes its requests.

    agent = create_agent(
        model=chat_model or config.get_chat_model(model_name, settings.TEMPERATURE),
        tools=[
            _make_search_tool(workspace, active, category_names, hybrid, top_k, max_searches, embeddings),
            _make_read_tool(workspace, category_names),
            _make_calculator_tool(workspace, category_names),
            _make_document_tool(workspace),
            _make_template_tool(templates.load_templates()),
            _make_diagram_tool(workspace),
        ],
        system_prompt=_system_prompt(workspace, categories, active_category_ids, max_searches),
    )
    messages = history[-settings.MAX_HISTORY_MESSAGES :] + [{"role": "user", "content": question}]

    # stream_mode="updates" yields after every step of the agent loop: {step name: new state}.
    stream = agent.stream({"messages": messages}, {"recursion_limit": settings.MAX_AGENT_STEPS}, stream_mode="updates")
    for update in stream:
        for new_state in update.values():
            for message in (new_state or {}).get("messages", []):
                # usage_metadata: the token counts LangChain attaches to every model reply.
                if isinstance(message, AIMessage) and message.usage_metadata:
                    usage = {
                        "model": model_name,
                        "input_tokens": message.usage_metadata["input_tokens"],
                        "output_tokens": message.usage_metadata["output_tokens"],
                        "reported_cost": message.response_metadata.get("cost"),
                    }
                    yield Event("usage", "", usage=usage)
                if isinstance(message, AIMessage) and message.tool_calls:
                    for call in message.tool_calls:
                        args = call["args"]
                        if call["name"] == "read_passages":
                            summary = ", ".join(f"[{number}]" for number in args.get("numbers", []))
                        else:
                            summary = (
                                args.get("query") or args.get("title") or args.get("name") or args.get("description") or str(args)
                            )
                        yield Event("tool_call", str(summary), tool=call["name"])
                elif isinstance(message, AIMessage):
                    yield Event("answer", message.text)
                elif isinstance(message, ToolMessage):
                    yield Event("tool_result", message.text, tool=message.name or "", sources=message.artifact or [])
            # The searches of this step embedded their queries: report those requests as well.
            # (The fake embedding model of the tests has no `usage` list.)
            embedding_requests = getattr(embeddings, "usage", [])
            for request in embedding_requests:
                yield Event("usage", "", usage=request)
            embedding_requests.clear()
