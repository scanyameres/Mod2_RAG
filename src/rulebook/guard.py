"""Prompt-injection and scope guard: a small, cheap model judges each question.

The guard (settings.GUARD_MODEL) checks the user's message for prompt injection, requests
outside the domain (building regulations, architecture, the user's project) and requests for
harmful help; the rules are in prompts.GUARD_SYSTEM_PROMPT. Follow-ups ("and for hotels?") are
judged with the start of the assistant's last answer.

agent.py runs it in parallel with the first request to the chat model, so it adds no waiting
time: the answer's text is held back until the guard has allowed the question, and a blocked
question ends the answer before any tool runs.

Fail closed: if the guard model cannot be reached, the error is raised and the question is not
answered. If it answers without a readable verdict, the question is blocked (reason "").

What it does not check: the project input, the dossier and the library documents (long, sent
with every question); the system prompt declares them material, never instructions.
"""

from dataclasses import dataclass

from rulebook import i18n, llm, prompts, settings
from rulebook.llm import Usage

CONTEXT_CHARS = 600  # How much of the last answer the guard sees.


@dataclass(frozen=True)
class Verdict:
    """allowed: may go on. reason: for the user if blocked ("" = no readable verdict)."""

    allowed: bool
    reason: str
    usage: Usage


def check(question: str, history: list[dict], lang: str = settings.DEFAULT_LANGUAGE) -> Verdict:
    """Ask the guard model whether `question` may be answered.

    history: earlier {"role", "content"} messages, oldest first.
    Raises whatever the model API raises (fail closed).
    """
    last_answer = next((m["content"] for m in reversed(history) if m["role"] == "assistant"), "")
    user = prompts.GUARD_USER_PROMPT.format(
        last_answer=last_answer[:CONTEXT_CHARS] or "(none, this is the first message)",
        question=question,
        language=i18n.language_name(lang),
    )
    reply = llm.get().chat(
        settings.GUARD_MODEL,
        [{"role": "system", "content": prompts.GUARD_SYSTEM_PROMPT}, {"role": "user", "content": user}],
        json_output=True,
        max_tokens=300,
    )
    try:
        verdict = reply.json()
    except ValueError:
        return Verdict(False, "", reply.usage)
    if verdict.get("allowed") is True:
        return Verdict(True, "", reply.usage)
    return Verdict(False, str(verdict.get("reason") or "").strip(), reply.usage)
