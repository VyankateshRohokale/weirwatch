"""Shows a diagnosis as one self-contained web page without JavaScript.

Text from the log comes from strangers. It is escaped, and if that ever failed, the page's
own security policy still forbids scripts, requests and forms.
"""

import base64
import hashlib
import json
import math
from collections.abc import Callable
from html import escape
from statistics import median

from weirwatch.answer import Result
from weirwatch.diagnosis import evidence_problem
from weirwatch.incident import Incident
from weirwatch.overview import PERIOD, per_period
from weirwatch.redact import redact_text
from weirwatch.report import ADVICE, TITLES, describe, printable, source

MAX_SERVERS = 20
SHADES = 7

_LIGHT = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
_DARK = list(reversed(_LIGHT))  # little is always close to the background


def _shades(colors: list[str]) -> str:
    return "".join(
        f".s{n}{{background:{color};color:{'#191919' if color in _LIGHT[:4] else '#fff'}}}"
        for n, color in enumerate(colors)
    )


STYLE = (
    """
:root{color-scheme:light dark;--page:#f9f9f9;--card:#fff;--ink:#191919;--soft:#666;
--line:#e7e7e7;--good:#0aac23;--bad:#dc3c3d}
@media(prefers-color-scheme:dark){:root{--page:#0b0b0b;--card:#191919;--ink:#efefef;
--soft:#9c9c9c;--line:#303030}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:960px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:28px;line-height:1.25;margin:0 0 4px}
h2{font-size:18px;margin:0 0 8px}
section{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:16px 20px;margin-top:16px}
p{margin:0 0 8px;overflow-wrap:anywhere}
.soft{color:var(--soft);font-size:14px}
dl{display:flex;flex-wrap:wrap;gap:8px 32px;margin:12px 0 0}
dt{color:var(--soft);font-size:14px}dd{margin:0;font-weight:600;overflow-wrap:anywhere}
ul,ol{margin:0;padding:0;list-style:none}
li{padding:10px 0;border-top:1px solid var(--line)}li:first-child{border-top:0}
code,pre{font:13px/1.5 ui-monospace,Consolas,monospace;overflow-wrap:anywhere;
white-space:pre-wrap;margin:4px 0 0;display:block}
.mark::before{content:"";display:inline-block;width:10px;height:10px;border-radius:50%;
margin-right:8px;background:var(--good)}
.mark.bad::before{border-radius:0;background:var(--bad)}
.wide{overflow-x:auto}
table{border-collapse:separate;border-spacing:2px;font-size:13px;
font-variant-numeric:tabular-nums}
th{font-weight:400;color:var(--soft);text-align:right;padding:4px 6px;white-space:nowrap}
tbody th{text-align:left;color:var(--ink);max-width:180px;overflow:hidden;
text-overflow:ellipsis}
td{min-width:56px;text-align:right;padding:6px;border-radius:4px}
td.none{color:var(--soft)}
summary{cursor:pointer}
summary:focus-visible{outline:2px solid #257de0;outline-offset:2px}
"""
    + _shades(_LIGHT)
    + f"@media(prefers-color-scheme:dark){{{_shades(_DARK)}}}"
)
_HASH = base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
POLICY = f"default-src 'none'; style-src 'sha256-{_HASH}'; base-uri 'none'; form-action 'none'"


def html(incident: Incident, result: Result, extra: str = "") -> str:
    """extra is finished HTML that comes after the diagnosis, for the demo."""
    answer = result.diagnosis
    title = TITLES[answer.cause]
    length = (incident.end - incident.start).total_seconds()
    facts = {
        "Cause": answer.cause,
        "Server": answer.affected_server or "none in particular",
        "Confidence": answer.confidence,
        "Found by": source(result),
    }
    body = [
        f"<h1>{text(title)}</h1>",
        f'<p class="soft">Incident {text(incident.id)}, '
        f"{incident.start:%Y-%m-%d %H:%M:%S} UTC, {length:.0f} seconds</p>",
        "<section><h2>Diagnosis</h2>",
        f"<p>{text(answer.explanation)}</p><dl>",
        *[f"<div><dt>{name}</dt><dd>{text(value)}</dd></div>" for name, value in facts.items()],
        "</dl></section>",
        extra,
        "<section><h2>Suggested fix</h2>",
        f'<p>{text(answer.suggested_fix)}</p><p class="soft">{ADVICE}</p></section>',
        *_evidence(incident, result),
        *_tables(incident, answer.affected_server),
        *_steps(result),
    ]
    return document(title, "\n".join(body))


def document(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{escape(POLICY)}">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{text(title)} - Weirwatch</title><style>{STYLE}</style></head>\n<body><main>\n"
        + body
        + "\n</main></body></html>\n"
    )


def text(value: str) -> str:
    return escape("\n".join(printable(line) for line in value.split("\n")))


def _evidence(incident: Incident, result: Result) -> list[str]:
    parts = ["<section><h2>Evidence</h2>"]
    if not result.diagnosis.evidence:
        parts.append("<p>None was given.</p>")
    else:
        parts.append(
            '<p class="soft">Checked against the recording. That shows that it is real, not that '
            "it explains the cause.</p><ul>"
        )
    for item in result.diagnosis.evidence:
        problem = evidence_problem(item, incident)
        where, what = describe(incident, item)
        mark = (
            '<span class="mark bad">Invalid' if problem else '<span class="mark">In the recording'
        )
        parts.append(f"<li>{mark}</span>: {text(where)}<code>{text(problem or what)}</code></li>")
    if result.diagnosis.evidence:
        parts.append("</ul>")
    return [*parts, "</section>"]


def _tables(incident: Incident, affected: str | None) -> list[str]:
    cells = per_period(incident)
    if not cells:
        return ["<section><h2>Servers over time</h2><p>There were no requests.</p></section>"]
    servers = sorted(cells, key=lambda name: (name != affected, name))[:MAX_SERVERS]
    rows = {server: cells[server] for server in servers}

    def typical(times: list[float]) -> float | None:
        answered = [ms for ms in times if ms > 0]
        return median(answered) if answered else None

    parts = [
        "<section><h2>Requests per server</h2>",
        f'<p class="soft">Final attempts in each {PERIOD} seconds. The more a colour '
        "stands out, the higher the number.</p>",
        *_table(rows, affected, lambda times: float(len(times)), "requests"),
        "</section><section><h2>Response time per server</h2>",
        f'<p class="soft">Median in milliseconds in each {PERIOD} seconds. Requests that '
        "a server never answered are not part of it.</p>",
        *_table(rows, affected, typical, "ms"),
        "</section>",
    ]
    if len(cells) > MAX_SERVERS:
        parts.insert(-1, f"<p>{len(cells) - MAX_SERVERS} more servers left out.</p>")
    return parts


def _table(
    rows: dict[str, list[list[float]]],
    affected: str | None,
    measure: Callable[[list[float]], float | None],
    unit: str,
) -> list[str]:
    values = {server: [measure(times) for times in row] for server, row in rows.items()}
    known = [value for row in values.values() for value in row if value]
    low, high = min(known, default=1), max(known, default=1)
    # At least a factor of 10 for all shades, so that tiny differences do not look dramatic.
    span = math.log(max(high / low, 10))
    columns = len(next(iter(rows.values())))
    parts = ['<div class="wide" tabindex="0"><table><thead><tr><th scope="col">second</th>']
    parts += [f'<th scope="col">{n * PERIOD}</th>' for n in range(columns)]
    parts.append("</tr></thead><tbody>")
    for server, row in values.items():
        name = text(server) + (" (affected)" if server == affected else "")
        parts.append(f'<tr><th scope="row" title="{name}">{name}</th>')
        for n, value in enumerate(row):
            if not value:
                parts.append(f'<td class="none">{"none" if value is None else 0}</td>')
                continue
            shade = min(SHADES - 1, int(math.log(value / low) / span * SHADES))
            hint = f"{text(server)}, second {n * PERIOD} to {(n + 1) * PERIOD}: {value:,.0f} {unit}"
            parts.append(f'<td class="s{shade}" title="{hint}">{value:,.0f}</td>')
        parts.append("</tr>")
    return [*parts, "</tbody></table></div>"]


def _steps(result: Result) -> list[str]:
    if result.source == "rules":
        return []
    tokens = result.prompt_tokens + result.answer_tokens
    parts = [
        "<section><h2>How the model got there</h2>",
        f'<p class="soft">{result.calls} calls, {tokens:,} tokens, '
        f"{result.seconds:.1f} seconds.</p><ol>",
    ]
    for number, step in enumerate(result.steps, start=1):
        arguments = ", ".join(f"{k}={json.dumps(v)}" for k, v in json.loads(step.arguments).items())
        parts.append(
            f"<li><details><summary>{number}. {text(step.tool)}({text(arguments)})</summary>"
            f"<pre>{text(step.result)}</pre></details></li>"
        )
    parts += [f"<li>An answer was sent back: {text(reason)}</li>" for reason in result.rejected]
    if result.failure:
        parts.append(f"<li>The model failed: {text(redact_text(result.failure))}</li>")
    else:
        parts.append("<li>The model gave its diagnosis.</li>")
    return [*parts, "</ol></section>"]
