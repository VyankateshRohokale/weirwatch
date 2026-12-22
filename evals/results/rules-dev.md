# rules, dev set, 27 incidents, 1 run(s)

| Measure | Result |
|---|---:|
| Correct cause | 27/27 (100%) |
| Correct cause and server | 27/27 (100%) |
| False alarms in healthy periods | 0/6 (0%) |
| Answers "unknown" | 0/27 (0%) |
| No usable answer from the model | 0/27 (0%) |
| Answers sent back once | 0/27 (0%) |
| Invalid evidence | 0/62 (0%) |
| Seconds per incident, median (highest) | 0.004 (0.010) |
| Tokens per incident, mean | 0 |

| Cause | Found (recall) | Right when given (precision) |
|---|---:|---:|
| `server_killed` | 3/3 (100%) | 3/3 (100%) |
| `slow_server` | 3/3 (100%) | 3/3 (100%) |
| `http_500s` | 3/3 (100%) | 3/3 (100%) |
| `flapping_health` | 3/3 (100%) | 3/3 (100%) |
| `bad_weights` | 3/3 (100%) | 3/3 (100%) |
| `traffic_spike` | 3/3 (100%) | 3/3 (100%) |
| `autoscaler_at_max` | 3/3 (100%) | 3/3 (100%) |
| `no_incident` | 6/6 (100%) | 6/6 (100%) |

No wrong answers.
