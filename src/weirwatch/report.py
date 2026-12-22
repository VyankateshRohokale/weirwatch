"""Shows a diagnosis in the terminal."""

import textwrap

from weirwatch.answer import Result
from weirwatch.diagnosis import Cause, Evidence, LogEvidence, evidence_problem, log_line
from weirwatch.incident import Incident
from weirwatch.overview import second, to_json
from weirwatch.redact import redact_dict

TITLES: dict[Cause, str] = {
    "server_killed": "A server stopped",
    "slow_server": "A server became slow",
    "http_500s": "A server answers with errors",
    "flapping_health": "Health checks fail and pass in turns",
    "bad_weights": "The weights overload a server",
    "traffic_spike": "Traffic spike, with room for more servers",
    "autoscaler_at_max": "Too much traffic, and no room for more servers",
    "no_incident": "No incident",
    "unknown": "Unknown cause",
}
ADVICE = "Weirwatch only suggests. It changed nothing."
MAX_SHOWN = 400


def printable(text: str) -> str:
    """Replace control characters. They could change the terminal or the reading direction."""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)


def source(result: Result) -> str:
    if result.source == "rules":
        return "fixed rules, no AI"
    if result.source == "llm":
        looks = f" and {len(result.steps)} looks at the data" if result.steps else ""
        return f"a language model, with {result.calls} calls{looks}"
    return f"fixed rules, because the language model failed: {result.failure}"


def describe(incident: Incident, item: Evidence) -> tuple[str, str]:
    """Return what is cited, and what the recording says there."""
    if isinstance(item, LogEvidence):
        line = log_line(incident, item.id)
        if line is None:
            return item.id, ""
        data = {name: value for name, value in redact_dict(line.data).items() if name != "level"}
        return f"{item.id}, second {second(incident, line):.1f}", to_json(data)[:MAX_SHOWN]
    period = f"second {item.from_second:g} to {item.to_second:g}"
    return f"metric, {period}", f"{item.stat} of {item.series[:MAX_SHOWN]} is {item.value:g}"


def text(incident: Incident, result: Result) -> str:
    answer = result.diagnosis
    lines = [f"{TITLES[answer.cause]} ({answer.cause})", ""]
    if answer.affected_server is not None:
        lines.append(f"  server      {answer.affected_server[:MAX_SHOWN]}")
    lines += [f"  confidence  {answer.confidence}", f"  found by    {source(result)}", ""]
    lines += [*_wrap(answer.explanation), "", "Evidence:" if answer.evidence else "No evidence."]
    for item in answer.evidence:
        problem = evidence_problem(item, incident)
        where, what = describe(incident, item)
        lines.append(f"  [{'INVALID' if problem else 'ok'}] {where}")
        lines.append(f"      {problem or what}")
    lines += ["", "Suggested fix:", *_wrap(answer.suggested_fix), f"  {ADVICE}"]
    return "\n".join(printable(line) for line in lines)


def _wrap(value: str) -> list[str]:
    return textwrap.wrap(value, 88, initial_indent="  ", subsequent_indent="  ")
