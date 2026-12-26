# Load harness smoke run

**Stand-in models: not representative, not a result**

This only shows that the harness runs end to end. Quote nothing from it. Command: `make load ARGS="--smoke"`.

| Offered/s | Sent/s | Processed/s | Lag start | Lag end | Lag slope/s | p95 to Kafka (s) | p95 to ClickHouse (s) | Sustained |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 500 | 499.9 | 424.5 | 481.0 | 4905.0 | 88.99 | 10.032 | 15.104 | no |

- 500/s: Backlog drained before the step (waited 2 s).

Conditions:

```json
{
  "cpu": "Intel64 Family 6 Model 170 Stepping 4, GenuineIntel",
  "logical_cores_host": 22,
  "docker_cpus": 22,
  "docker_memory_mib": 5923,
  "docker_version": "29.5.3",
  "scorer_settings": {
    "MODEL_ALIAS": "production",
    "FLOW_CLF_MODEL": "dryrun-flow-clf",
    "FLOW_AE_MODEL": "dryrun-flow-ae"
  },
  "model_versions": [
    "dryrun-flow-ae@3",
    "dryrun-flow-clf@3"
  ],
  "partitions": {
    "raw.flows": 6,
    "alerts.scored": 6
  },
  "git_commit": "da30774",
  "git_dirty": true
}
```
