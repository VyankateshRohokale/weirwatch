"""Records incidents of Loadweir and finds their likely cause."""

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

from weirwatch import answer, incident, investigator, llm, page, recorder, report, single


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weirwatch", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="record a running Loadweir")
    record.add_argument("--config", type=Path, required=True, help="Loadweir's config file")
    record.add_argument("--log", type=Path, required=True, help="the file Loadweir logs to")
    record.add_argument("--metrics", default="http://127.0.0.1:9090/metrics", metavar="URL")
    record.add_argument("--seconds", type=float, default=60, help="how long (default: 60)")
    record.add_argument("--every", type=float, default=2, help="seconds between metric samples")
    record.add_argument("--out", type=Path, default=Path("incidents"), help="folder for the file")

    show = commands.add_parser("show", help="summarize an incident file")
    show.add_argument("file", type=Path)

    diagnose = commands.add_parser("diagnose", help="find the cause of an incident")
    diagnose.add_argument("file", type=Path)
    diagnose.add_argument(
        "--with",
        dest="approach",
        choices=["rules", "single", "investigator"],
        default="rules",
        help="fixed rules, or a language model at Groq with one call or step by step",
    )
    diagnose.add_argument("--model", default=llm.DEFAULT_MODEL, help="default: %(default)s")
    diagnose.add_argument("--json", action="store_true", help="print everything as JSON")
    diagnose.add_argument("--html", type=Path, metavar="FILE", help="also write a web page")

    args = parser.parse_args(argv)
    if args.command == "diagnose" and args.html and args.html.suffix != ".html":
        parser.error("the name of the web page has to end with .html")
    try:
        if args.command == "record":
            source = recorder.Source(args.config, args.log, args.metrics)
            item = recorder.record(
                source,
                args.seconds,
                args.every,
                started=lambda: print("recording", file=sys.stderr, flush=True),
            )
            print(incident.save(item, args.out))
        elif args.command == "show":
            print(summary(incident.load(args.file)))
        else:
            item = incident.load(args.file)
            if args.approach == "rules":
                result = answer.by_rules(item)
            else:
                print(f"asking {args.model} at Groq", file=sys.stderr, flush=True)
                key = os.environ.get(llm.KEY_VARIABLE, "")
                approach = single if args.approach == "single" else investigator
                result = approach.diagnose(item, llm.Groq(key, args.model))
            print(result.model_dump_json(indent=2) if args.json else report.text(item, result))
            if args.html:
                args.html.write_text(page.html(item, result), encoding="utf-8")
                print(f"wrote {args.html}", file=sys.stderr)
    except (recorder.RecordError, incident.IncidentError, llm.LLMError, OSError) as err:
        print(f"weirwatch: {err}", file=sys.stderr)
        return 1
    return 0


def summary(item: incident.Incident) -> str:
    events = Counter(str(line.data.get("event", "(plain text)")) for line in item.logs)
    failed = sum(sample.error is not None for sample in item.metrics)
    lines = [
        f"incident {item.id}",
        f"  from    {item.start:%Y-%m-%d %H:%M:%S} UTC",
        f"  length  {(item.end - item.start).total_seconds():.1f} s",
        f"  metrics {len(item.metrics)} samples, {failed} failed",
        f"  logs    {len(item.logs)} lines",
    ]
    # repr() of a name from the log, so that it cannot send control codes to the terminal
    lines += [f"    {count:>6} {name!r}" for name, count in events.most_common()]
    return "\n".join(lines)
