# Weirwatch

Weirwatch investigates incidents of [Loadweir](https://github.com/VyankateshRohokale/loadweir),
an HTTP load balancer. Work in progress.

**Working now:** recording an incident into one file, with secrets removed, and
[72 test incidents](evals/README.md) with known causes, scoring, and a diagnosis by fixed rules, shown in the
terminal or as a web page.
**Built, but only tested with a fake model so far:** a diagnosis with a language model, in one
call or step by step.
**Planned:** tests with a real model, and a demo.

## Record an incident

Needs [uv](https://docs.astral.sh/uv/). Loadweir's log must go to a file:

```sh
loadweir -config lw.yaml > lw.log
uv run weirwatch record --config lw.yaml --log lw.log --seconds 60
uv run weirwatch show incidents/<id>.json.gz
```

The recorder only reads. It watches from the moment it starts, so it cannot look back.

## Find the cause

```sh
uv run weirwatch diagnose incidents/<id>.json.gz
uv run weirwatch diagnose incidents/<id>.json.gz --html report.html
```

This uses fixed [rules](src/weirwatch/rules.py) and no AI. The answer names a cause, the
affected server, log lines and metric values as evidence, and a suggested fix. Weirwatch only
suggests: it never changes anything. The evidence is checked against the incident, which proves
that it is real but not that it explains the cause.

`--html` also writes a [web page](src/weirwatch/page.py): one file that works offline, with the
diagnosis, the evidence, requests and response times per server, and each step of a language model.
It has no JavaScript, and its security policy forbids scripts and requests, because it shows text
from the log. `--json` prints everything for other programs.

### With a language model

```sh
uv run weirwatch diagnose incidents/<id>.json.gz --with single
```

This sends an [overview](src/weirwatch/overview.py) of the incident to a model at
[Groq](https://console.groq.com/docs) and asks [one question](src/weirwatch/single.py). The key
comes from the environment variable `GROQ_API_KEY`.

With `--with investigator`, the model gets only a short brief and looks for itself. The
[loop](src/weirwatch/investigator.py) is written here, without a framework: the model picks one of
four [tools](src/weirwatch/tools.py), the code runs it and sends back the result, until the model
gives its answer. The tools search the log, read a metric, compare the servers and list the scaling
events. The result shows every step.

- **Limits:** 6 looks, then the model has to answer. At most 36,000 tokens and 180 seconds of
  thinking per incident. The code enforces this, not the instructions.
- **Read-only:** the tools see one recording in memory. None can open a file, use the network or
  start a program.
- **Size:** a recording can have a million tokens. The overview has a few thousand. It counts and
  groups, and does not judge.
- **Privacy:** secrets are removed when recording, in the overview, and once more before sending.
  Server names, error texts and the config do leave your computer.
- **Untrusted logs:** text from the log cannot leave its line or close the data block. The model
  can only fill in a form or use the four tools. Nothing it says is run. This limits the damage
  but cannot stop a model from being fooled: a wrong answer that cites real log lines gets through.
- **Mistakes:** an answer with the wrong form or invalid evidence is sent back once. Invalid
  evidence that remains is listed in the result.
- **Failures:** there is a time limit, at most 3 attempts, and a longer pause after each. Then the
  rules answer instead, and the result says `"source": "fallback"`.

## The incident file

Gzip-compressed JSON, described by [`incident.py`](src/weirwatch/incident.py):

| Field | Content |
|---|---|
| `format_version`, `id` | 1, and a random ID that is also the file name |
| `start`, `end` | the time window |
| `config` | Loadweir's config file. Settings that the file leaves out have default values and are not listed |
| `logs` | log lines with the IDs `L1`, `L2`, ... to cite as evidence |
| `metrics` | all `loadweir_` metrics every 2 seconds; a failed read is kept with its error |

Nothing in the file says that a fault was injected. Comments in the config and its `faults`
block are left out, unknown fields are refused, and Loadweir's list of injected faults
is not accepted as a log.

## Secrets

Secrets are removed before the file is written, so they never reach the disk or an AI
model. The rules are in [`redact.py`](src/weirwatch/redact.py): values with a telling name
(`password`, `token`), logins in URLs, known key formats and e-mail addresses.

**Limit:** a secret that looks like an ordinary word, such as `/reset/bluehorse`, is not
found. Look at a file before you share it.

## Tests

```sh
uv run ruff check && uv run mypy src tests evals && uv run pytest
```
