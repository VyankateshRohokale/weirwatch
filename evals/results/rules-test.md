# rules, test set, 45 incidents, 1 run(s)

| Measure | Result |
|---|---:|
| Correct cause | 45/45 (100%) |
| Correct cause and server | 45/45 (100%) |
| False alarms in healthy periods | 0/10 (0%) |
| Answers "unknown" | 0/45 (0%) |
| No usable answer from the model | 0/45 (0%) |
| Answers sent back once | 0/45 (0%) |
| Invalid evidence | 0/104 (0%) |
| Seconds per incident, median (highest) | 0.002 (0.005) |
| Tokens per incident, mean | 0 |

| Cause | Found (recall) | Right when given (precision) |
|---|---:|---:|
| `server_killed` | 5/5 (100%) | 5/5 (100%) |
| `slow_server` | 5/5 (100%) | 5/5 (100%) |
| `http_500s` | 5/5 (100%) | 5/5 (100%) |
| `flapping_health` | 5/5 (100%) | 5/5 (100%) |
| `bad_weights` | 5/5 (100%) | 5/5 (100%) |
| `traffic_spike` | 5/5 (100%) | 5/5 (100%) |
| `autoscaler_at_max` | 5/5 (100%) | 5/5 (100%) |
| `no_incident` | 10/10 (100%) | 10/10 (100%) |

No wrong answers.
