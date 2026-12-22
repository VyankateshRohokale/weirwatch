"""Finds the cause with one question to a language model about an overview of the incident."""

import json

from weirwatch.answer import (
    GUIDE,
    MAX_PROBLEM,
    MAX_REPEATED,
    SUBMIT,
    Result,
    check,
    finish,
    rejection,
    submit_tool,
)
from weirwatch.diagnosis import Diagnosis
from weirwatch.incident import Incident
from weirwatch.llm import MAX_QUESTION, LLMError, Message, Model, Reply, estimate_tokens
from weirwatch.overview import overview

INSTRUCTIONS = (
    "You investigate incidents of Loadweir, an HTTP load balancer. Find the root cause in the "
    "data of one time window and call submit_diagnosis once.\n\n" + GUIDE
)


# What a correction adds. JSON can need two characters for one.
_CORRECTION = (2 * (MAX_PROBLEM + MAX_REPEATED) + 300) // 3


def questions(incident: Incident) -> list[Message]:
    fixed = estimate_tokens(json.dumps([INSTRUCTIONS, submit_tool()])) + 100
    text = _cut(overview(incident), MAX_QUESTION - fixed - _CORRECTION)
    return [
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": f"<data>\n{text}\n</data>"},
    ]


def _cut(text: str, limit: int) -> str:
    """Leave out the last lines if there are too many tokens, and say so."""
    lines = text.split("\n")
    if estimate_tokens(json.dumps(text)) <= limit:
        return text
    while lines and estimate_tokens(json.dumps("\n".join(lines))) > limit:
        lines.pop()
    return "\n".join([*lines, "(the rest was left out to save space)"])


def diagnose(incident: Incident, model: Model) -> Result:
    """Ask once, and once more if the answer has mistakes. Without an answer, use the rules."""
    messages = questions(incident)
    replies: list[Reply] = []
    rejected: list[str] = []
    answer: Diagnosis | None = None
    problems: list[str] = []
    failure = None
    blocked = False
    for _ in range(2):
        try:
            reply = model.ask(messages, [submit_tool()], SUBMIT)
        except LLMError as err:
            failure, blocked = str(err), err.blocked
            break
        replies.append(reply)
        latest, found = check(reply, incident)
        if latest is not None:
            answer, problems = latest, found
        if not found:
            break
        failure = "; ".join(found)
        if len(replies) == 1:
            rejected.append(failure)
        messages = [*messages, {"role": "user", "content": rejection(reply, found)}]
    return finish(incident, answer, problems, failure, blocked, replies, rejected)
