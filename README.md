# Weirwatch

Weirwatch investigates incidents of [Loadweir](https://github.com/VyankateshRohokale/loadweir),
an HTTP load balancer. Work in progress.

**Working now:** recording an incident into one file, with secrets removed, and
[72 test incidents](evals/README.md) with known causes.
**Planned:** scoring, rules, and an AI investigator that must show its evidence.

## Record an incident

Needs [uv](https://docs.astral.sh/uv/). Loadweir's log must go to a file:

```sh
loadweir -config lw.yaml > lw.log
uv run weirwatch record --config lw.yaml --log lw.log --seconds 60
uv run weirwatch show incidents/<id>.json.gz
```

The recorder only reads. It watches from the moment it starts, so it cannot look back.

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
