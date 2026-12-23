# Test incidents

72 incidents recorded from a real [Loadweir](https://github.com/VyankateshRohokale/loadweir)
with faults injected on purpose. The definitions and rules below were committed before
any incident was recorded.

| | Development | Test |
|---|---:|---:|
| Each of the 7 faults | 3 | 5 |
| Healthy | 6 | 10 |
| **Total** | **27** | **45** |

Only the development set may be used for tuning.

## Definitions

| Label | Meaning | Affected server |
|---|---|---|
| `server_killed` | A server stops during the window and stays down | that server |
| `slow_server` | One server needs 5 to 20 times longer per request from some moment on | that server |
| `http_500s` | One server answers 20 to 90% of requests with status 500 | that server |
| `flapping_health` | One server's health check keeps switching between passing and failing, while its other answers are fine | that server |
| `bad_weights` | The weights do not match what the servers can handle, so the smallest one gets the most traffic and is overloaded | the overloaded server |
| `traffic_spike` | Traffic grows to at least 3 times its rate, and the autoscaler **still has room** | none |
| `autoscaler_at_max` | Traffic is more than all servers can handle, and the autoscaler is **at its maximum** | none |
| `healthy` | No fault. Some have up to 1.5 times more traffic, run at the maximum with little load, or get requests for missing pages | none |

## Two setups

- **Fixed:** 3 servers of different sizes, weighted round robin. Faults come from the
  small test servers in [`lab/server.py`](lab/server.py).
- **Scaled:** Loadweir starts its own demo servers and autoscales between 2 and at most
  3 to 7. Faults come from Loadweir's fault injection.

`server_killed`, `slow_server`, `http_500s` and `healthy` use both setups. Flapping and bad
weights need the fixed one, and the two traffic faults need the scaled one. So the config
narrows down the possible faults, but never gives one away.

## Rules for recording

- One seed decides everything that is random: loads, sizes, targets, moments, order.
- Each window is 45 s. A fault starts 8 to 18 s after its beginning. Bad weights are wrong
  from the start.
- A recording only counts if the fault really happened, checked against the definition:

| Label | Needed |
|---|---|
| `server_killed` | the server became unhealthy |
| `slow_server` | it answered at least 20 requests after the start of the fault |
| `http_500s` | at least 5 answers with status 500 |
| `flapping_health` | its health changed at least 4 times |
| `bad_weights` | its mean latency is over 3 times what one request takes |
| `traffic_spike` | at least 1 server was added, and fewer than the maximum are running at the end |
| `autoscaler_at_max` | all allowed servers were started, and the autoscaler was blocked |
| `healthy` | no answer with status 5xx, and no server became unhealthy |

- The log must be complete: it and the request counter in the metrics may differ by at most
  5 requests.
- It also does not count if the test program itself stalled for over 0.25 s before the end of
  the window. All servers would seem to pause at once, which is not the labeled fault. This
  rule was added after a trial in which a healthy run collapsed.
- Otherwise it is recorded again with new random values. `attempt` in the labels counts this.
  Whether an incident is hard to diagnose is never a reason to repeat it.

## Labels

Labels are in `labels/`, apart from `incidents/`, and only the scoring reads them. The
recorder is never told what was injected. `uv run python -m lab.check` (in `evals/`) checks
that no incident contains a label, and measures how far one gets by looking only at the
config or the time of recording.

## What was recorded

72 incidents on 22 December 2026, with Loadweir at commit `4d118b1`, six at a time on one
laptop. 53 counted at the first attempt. The other 19 needed 39 repeats:

| Why a recording was repeated | Times |
|---|---:|
| The test program stalled for over 0.25 s | 34 |
| A metrics reading failed, so completeness could not be checked | 2 |
| Log and metrics differed by 22 requests | 1 |
| `traffic_spike` ended at the maximum, so it was not a spike by definition | 2 |

The stalls came in bursts across all parallel runs, whatever the fault. Their cause is unknown.
During one burst two runs also had too many open files. No kept incident of the fixed setup
shows a failed request, retry or health check on a server that was meant to be healthy.

Correct answers on the 45 test incidents **without looking at any log or metric**, learned from
the development set:

| Looking only at | Correct |
|---|---:|
| nothing (always "healthy") | 10 |
| fixed or scaled setup | 10 |
| the whole config | 9 |
| the time of recording | 9 |

So these give no useful hint with 27 examples to learn from. A person who reads the config can
still narrow the faults down, as described under "Two setups".

## Rules on the development set

`uv run python -m lab.score --approach rules` compares an approach with the labels and saves
every answer in `results/`. The [rules](../src/weirwatch/rules.py) use no AI. They find 27 of 27
causes and servers on the [development set](results/rules-dev.md), without a false alarm.

**This is not a measure of quality:** the rules were written while looking at these incidents,
by the author of the faults.

After the freeze they ran once on the test set: [45 of 45](results/rules-test.md) causes and servers,
and no false alarm in 10 healthy incidents. Nothing was changed afterwards.

A better hint came from 12 trial recordings that are not part of the 72: the first version got
11 right. It took a server that never answered for a fast one, because Loadweir logs
`server_ms: 0` for it. That is fixed.

## Scoring a language model

`--approach single` asks a model once per incident, and `--approach investigator` lets it look for
itself. Both get the same definitions and rules for the answer. Answers by the rules that stand in
for a failed model count as wrong, not as a success of the model.

## The final test

**The main result is 1 run per incident:** each approach answers once for each of the 45 test
incidents. After that, 5 of them are asked 2 more times, to see if the answers of the model change.
They were drawn with a fixed seed from the IDs alone and are saved in
[`repeats.json`](repeats.json). They get their own report and never count for the main result.
**The test of the language model was started and stopped early**, because of the free daily token
limit. Its few saved answers were not scored. Only the rules have a result on the test set.

```sh
uv run python -m lab.final             # start, and go on the next day
uv run python -m lab.final --progress  # how far it is
```

- **Frozen:** the rules, the instructions, all settings, the scoring, the list of repeats and the test
  incidents have checksums in [`frozen.json`](frozen.json). The test refuses to run if one of them changed.
- **No tuning on the test set:** before the freeze, the real model was asked only about one
  development incident. That [trial](results/trial-1/README.md) led to technical fixes. A
  [second one](results/trial-2) on the same incident gave a usable answer in both approaches.
  Then 5 other development incidents, [drawn at random](results/pilot/incidents.json), showed one
  more technical mistake: a refused call used up the correction of the answer. The instructions and
  the rules were not changed to get more answers right.
- **Trial first:** one development incident per approach (`--trial`). If the model gives no usable
  answer there, the test does not touch the test set.
- **Limits per minute:** it waits until the last 60 seconds leave enough room. No question is
  larger than 5,300 tokens by the estimate of the code, plus 2,500 for the answer.
- **Limits per day:** it counts the last 24 hours and stops before a limit is reached.
- **Nothing twice:** every reply is saved at once. An investigation that stopped halfway goes on
  from the saved replies, without asking again.
- **Limits and lost connections are no wrong answers:** the request is repeated. After 3 attempts
  the test stops, and goes on with the same incident later. The report says how often that
  happened.

`--dry-run` plays all of it on development incidents, with a fake clock and a fake provider that
checks the limits by itself and fails some requests on purpose. It needs no key and no network.

## Limits

- The incidents come from one program on one machine, with simulated servers and traffic.
  Results say little about other systems.
- Each incident has exactly one fault, and it starts inside the window.
- In `autoscaler_at_max`, all servers turn unhealthy again and again, because overloaded
  servers time out. That is how Loadweir reacts, and it makes this fault easy to notice.
- In two `bad_weights` incidents another server is slow for a while too, because it gets the
  traffic of the overloaded one.

## Record again

```sh
cd evals && uv run python -m lab.run --loadweir PATH --out FOLDER
```

This needs Linux. The plans are the same each time, the timing is not.
