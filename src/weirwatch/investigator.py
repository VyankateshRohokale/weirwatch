"""Finds the cause step by step: the model picks a tool, this code runs it, and so on.

Every limit is enforced here and not left to the model.
"""

import json

from weirwatch.answer import (
    GUIDE,
    SUBMIT,
    Result,
    Step,
    check,
    finish,
    rejection,
    submit_tool,
)
from weirwatch.diagnosis import Diagnosis
from weirwatch.incident import Incident
from weirwatch.llm import (
    MAX_ANSWER_TOKENS,
    MAX_QUESTION,
    LLMError,
    Message,
    Model,
    Reply,
    Tool,
    estimate_tokens,
)
from weirwatch.tools import TOOLS, Toolbox, descriptions

MAX_STEPS = 6  # questions before the model has to give its answer
MAX_CONTEXT = 4_500  # tokens in one question; Groq allows 8,000 a minute with the answer
MAX_TOKENS = 43_000  # for one incident
MAX_SECONDS = 180  # of waiting for the model, for one incident
_ONE_CALL = MAX_CONTEXT + MAX_ANSWER_TOKENS
LAST = f"No looks are left. Call {SUBMIT} now with what you know."
REMOVED = "(removed to save space, ask again if you need it)"

INSTRUCTIONS = (
    "You investigate incidents of Loadweir, an HTTP load balancer. Find the root cause of what "
    f"happened in one time window. You have at most {MAX_STEPS} tool calls. Look at the servers "
    "and at the events that stand out, compare the start with the end, and check your idea "
    "before you call submit_diagnosis. Call it early if the cause is clear.\n\n" + GUIDE
)


def tools() -> list[Tool]:
    return [*descriptions(), submit_tool()]


def diagnose(incident: Incident, model: Model) -> Result:
    box = Toolbox(incident)
    offered = tools()
    fixed = estimate_tokens(json.dumps(offered))
    messages: list[Message] = [
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": f"<data>\n{box.brief()}\n</data>"},
    ]
    replies: list[Reply] = []
    rejected: list[str] = []
    steps: list[Step] = []
    answer: Diagnosis | None = None
    problems: list[str] = []
    failure: str | None = None
    blocked = told = refused = False

    while True:
        used = sum(reply.prompt_tokens + reply.answer_tokens for reply in replies)
        may_look = (
            not rejected
            and len(replies) < MAX_STEPS
            # Enough has to be left for this step, a refused call, the answer and one correction.
            and used + 4 * _ONE_CALL <= MAX_TOKENS
            and sum(reply.seconds for reply in replies) < MAX_SECONDS
        )
        if not may_look and not rejected and not told:
            told = True
            messages.append({"role": "user", "content": LAST})
        _shorten(messages, MAX_CONTEXT - fixed, MAX_QUESTION - fixed)
        try:
            # Some models call another tool although one is forced. So no other one is offered.
            if may_look:
                reply = model.ask(messages, offered, None)
            else:
                reply = model.ask(messages, [submit_tool()], SUBMIT)
        except LLMError as err:
            failure, blocked = str(err), err.blocked
            break
        replies.append(reply)

        if may_look and reply.tool in TOOLS and not reply.error:
            arguments, result = box.run(reply.tool, reply.arguments)
            steps.append(Step(tool=reply.tool, arguments=arguments, result=result))
            messages += _exchange(f"call_{len(steps)}", reply.tool, arguments, result)
            continue
        if may_look and reply.tool != SUBMIT:
            # Not an answer yet, so this costs a step and not the only correction.
            problem = reply.error or "there is no such tool"
            messages.append({"role": "user", "content": f"That call failed: {problem[:500]}"})
            continue

        if not refused and (reply.error or reply.tool != SUBMIT):
            # Not an answer yet: it asked for one more look. That is refused once, and does not
            # use up the correction of the answer.
            refused = True
            problem = reply.error or f"only {SUBMIT} is left"
            messages.append({"role": "user", "content": f"That call failed: {problem[:500]}"})
            continue

        latest, found = check(reply, incident)
        if latest is not None:
            answer, problems = latest, found
        if not found:
            break
        failure = "; ".join(found)
        if rejected:
            break
        rejected.append(failure)
        messages.append({"role": "user", "content": rejection(reply, found)})
    return finish(incident, answer, problems, failure, blocked, replies, rejected, steps)


def _exchange(call_id: str, tool: str, arguments: str, result: str) -> list[Message]:
    call = {"id": call_id, "type": "function", "function": {"name": tool, "arguments": arguments}}
    return [
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": call_id, "content": f"<data>\n{result}\n</data>"},
    ]


def _shorten(messages: list[Message], limit: int, most: int) -> None:
    """Remove the oldest tool results until the question fits.

    The newest one stays, unless even that is more than the provider allows.
    """
    results = [message for message in messages if message["role"] == "tool"]
    for message in results:
        if estimate_tokens(json.dumps(messages)) <= (most if message is results[-1] else limit):
            return
        message["content"] = REMOVED
