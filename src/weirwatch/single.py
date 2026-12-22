"""Finds the cause with one question to a language model about an overview of the incident."""

from weirwatch.answer import GUIDE, SUBMIT, Result, check, finish, rejection, submit_tool
from weirwatch.diagnosis import Diagnosis
from weirwatch.incident import Incident
from weirwatch.llm import LLMError, Message, Model, Reply
from weirwatch.overview import overview

INSTRUCTIONS = (
    "You investigate incidents of Loadweir, an HTTP load balancer. Find the root cause in the "
    "data of one time window and call submit_diagnosis once.\n\n" + GUIDE
)


def questions(incident: Incident) -> list[Message]:
    return [
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": f"<data>\n{overview(incident)}\n</data>"},
    ]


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
