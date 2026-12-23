"""Model access: one small interface for chat completions (with tools, JSON output, streaming)
and embeddings, over any OpenAI-compatible API (OpenRouter today; an EU provider or a local
server later only needs another base URL).

Everything else calls `llm.get()`; tests call `llm.use(FakeLLM(...))`, so no test needs a key.

Messages and tools use the OpenAI chat format:
    messages = [{"role": "system" | "user" | "assistant" | "tool", "content": "..."}, ...]
    tools    = [{"type": "function", "function": {"name", "description", "parameters"}}]
An assistant message that called tools is passed back as returned in `Reply.message`.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from rulebook import config, settings


@dataclass
class Usage:
    """Tokens and cost of one request. cost None = the provider reported none."""

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float | None = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Reply:
    """The answer of one chat request."""

    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    finish_reason: str = "stop"

    @property
    def message(self) -> dict:
        """The assistant message to append to the conversation for the next round."""
        message: dict = {"role": "assistant", "content": self.text or ""}
        if self.tool_calls:
            message["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                for c in self.tool_calls
            ]
        return message

    def json(self) -> dict:
        """The reply text parsed as JSON (the first {...} block). Raises ValueError if none."""
        text = self.text or ""
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError(f"no JSON object in reply: {text[:200]!r}")
        return json.loads(text[start : end + 1])


@dataclass
class Embedded:
    vectors: list[list[float]]
    usage: Usage


class LLM:
    """Interface. `on_delta`, if given, receives the answer text piece by piece (streaming)."""

    def chat(
        self,
        model: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        json_output: bool = False,
        max_tokens: int = 8000,
        on_delta: Callable[[str], None] | None = None,
    ) -> Reply:
        raise NotImplementedError

    def embed(self, texts: list[str]) -> Embedded:
        raise NotImplementedError


class OpenRouterLLM(LLM):
    """OpenAI-compatible HTTP API (OpenRouter). Asks OpenRouter to report each request's cost."""

    def __init__(self, base_url: str = config.OPENROUTER_BASE_URL, api_key: str | None = None) -> None:
        from openai import OpenAI

        self._client = OpenAI(base_url=base_url, api_key=api_key or config.api_key(), timeout=120)

    def chat(self, model, messages, tools=None, json_output=False, max_tokens=8000, on_delta=None) -> Reply:
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "temperature": settings.TEMPERATURE,
            "max_tokens": max_tokens,
            "extra_body": {"usage": {"include": True}},
        }
        if tools:
            kwargs["tools"] = tools
        if json_output:
            kwargs["response_format"] = {"type": "json_object"}
        if on_delta is None:
            response = self._client.chat.completions.create(**kwargs)
            choice = response.choices[0]
            calls = [
                ToolCall(c.id, c.function.name, _arguments(c.function.arguments))
                for c in (choice.message.tool_calls or [])
            ]
            return Reply(choice.message.content or "", calls, _usage(model, response.usage), choice.finish_reason or "stop")
        # Streaming: collect text and tool-call fragments; the last chunk carries the usage.
        text, finish, usage = [], "stop", Usage(model)
        partial: dict[int, dict] = {}
        for chunk in self._client.chat.completions.create(stream=True, stream_options={"include_usage": True}, **kwargs):
            if chunk.usage:
                usage = _usage(model, chunk.usage)
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            if delta.content:
                text.append(delta.content)
                on_delta(delta.content)
            for c in delta.tool_calls or []:
                entry = partial.setdefault(c.index, {"id": "", "name": "", "arguments": ""})
                entry["id"] = c.id or entry["id"]
                if c.function:
                    entry["name"] += c.function.name or ""
                    entry["arguments"] += c.function.arguments or ""
            finish = choice.finish_reason or finish
        calls = [ToolCall(e["id"], e["name"], _arguments(e["arguments"])) for _, e in sorted(partial.items())]
        return Reply("".join(text), calls, usage, finish)

    def embed(self, texts: list[str]) -> Embedded:
        vectors, tokens = [], 0
        for start in range(0, len(texts), settings.EMBEDDING_BATCH_SIZE):
            response = self._client.embeddings.create(
                model=settings.EMBEDDING_MODEL, input=texts[start : start + settings.EMBEDDING_BATCH_SIZE]
            )
            vectors += [item.embedding for item in response.data]
            tokens += response.usage.prompt_tokens if response.usage else 0
        cost = tokens * settings.EMBEDDING_PRICE_PER_MILLION_TOKENS / 1_000_000
        return Embedded(vectors, Usage(settings.EMBEDDING_MODEL, tokens, 0, cost))


def _arguments(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"_raw": raw}
    return value if isinstance(value, dict) else {"_raw": raw}


def _usage(model: str, usage) -> Usage:
    if usage is None:
        return Usage(model)
    extra = getattr(usage, "model_extra", None) or {}
    cost = extra.get("cost", getattr(usage, "cost", None))
    return Usage(model, usage.prompt_tokens or 0, usage.completion_tokens or 0, float(cost) if cost is not None else None)


@dataclass
class FakeLLM(LLM):
    """For tests: answers with `script(model, messages, tools)` → Reply | str | dict.

    A str becomes a text reply, a dict a JSON text reply. Each request is recorded in `calls`.
    Embeddings are deterministic vectors from the text's characters (similar texts, similar
    vectors), so search tests need no network.
    """

    script: Callable[[str, list[dict], list[dict] | None], "Reply | str | dict"] = lambda m, msgs, t: "ok"
    calls: list[dict] = field(default_factory=list)
    dimensions: int = 32

    def chat(self, model, messages, tools=None, json_output=False, max_tokens=8000, on_delta=None) -> Reply:
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        result = self.script(model, messages, tools)
        if isinstance(result, dict):
            result = json.dumps(result)
        if isinstance(result, str):
            result = Reply(result, [], Usage(model, 100, 20, 0.0001))
        if on_delta and result.text:
            for word in result.text.split(" "):
                on_delta(word + " ")
        return result

    def embed(self, texts: list[str]) -> Embedded:
        vectors = []
        for text in texts:
            v = [0.0] * self.dimensions
            for ch in text.lower():
                v[ord(ch) % self.dimensions] += 1.0
            vectors.append(v)
        return Embedded(vectors, Usage(settings.EMBEDDING_MODEL, sum(len(t) // 4 for t in texts), 0, 0.0))


_current: LLM | None = None


def get() -> LLM:
    """The provider in use (OpenRouter unless a test installed another)."""
    global _current
    if _current is None:
        _current = OpenRouterLLM()
    return _current


def use(provider: LLM | None) -> None:
    """Install a provider (tests: a FakeLLM); None goes back to OpenRouter on next use."""
    global _current
    _current = provider
