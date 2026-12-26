# Why the flow scorer's speed varies

**Stand-in models: not representative, not a result.** These notes prepare the bottleneck fix of
the scorer load test. Quote no number from here. Measured on 2026-12-25 on the development laptop
(Intel Core Ultra 7 155H, 22 logical cores, a 6 GB Docker VM), on battery for the whole session.

## Short answer

- **What limits the scorer:** checking each message against its JSON Schema contract, in pure
  Python, on one thread. In the smoke run it was measured in, parsing plus the check took 121 ms
  of the 151 ms a batch of 64 needed.
- **What makes it vary (likely):** everything rides on that one thread, so the speed follows how
  much of a fast core it gets. The same check on the same messages took 212 to 318 ms per batch
  while other work kept the host 60-90% busy.
- **What makes it worse:** the scorer's own idle worker threads spin. ONNX Runtime and LightGBM
  kept 2 or more extra cores busy during pure Python work.
- **Not proven:** the 133 events/s run itself. It stored no per-stage times, and it could not be
  repeated (see "What is missing").

## The runs

| Run | Processed/s | Source |
| --- | --- | --- |
| Earlier smoke run | about 435 | reported by the session that ran it; the file was overwritten |
| Earlier smoke run | 133.3 | the previous `eval/load/smoke/result.json`, now overwritten |
| Smoke run with the sampler | 424.5 | `eval/load/smoke/result.json`, `eval/load/variance/run-1.json` |
| Second run with the sampler | none | stopped before the replay: ClickHouse was not ingesting |

One batch in the sampled run (from `run-1.json`, 85 s, 422 events/s over that window):

| Part of the batch | ms |
| --- | --- |
| Parse and contract check | 121.2 |
| ONNX, both models | 1.3 |
| SHAP (averaged over all batches; 31% of them needed it) | 8.6 |
| Rest of the handler (features, alerts, Redis, publish) | 10.3 |
| Poll and commit | 10.1 |

Within that run the speed went from about 500-640 to about 340-450 events/s as the share of events
that raise an alert rose from about 1% to 3-10%. SHAP and publishing run only for alerts, so which
part of the dataset is being replayed probably moves the number too.

## One batch, stage by stage, on a busy host

Median ms per batch of 64 real `raw.flows` messages, as wall / CPU (all threads), 12 batches per
setting, one throwaway container per setting. The host was 60-90% busy with unrelated work, so
compare CPU with wall inside a column. Differences in wall time between columns also carry the
host's load.

| Stage | LightGBM default (22), ONNX 2 | LightGBM 4, ONNX 2 | LightGBM 1, ONNX 2 | LightGBM 1, ONNX 1 |
| --- | --- | --- | --- | --- |
| Parse JSON | 6.4 / 113 | 4.3 / 24 | 4.1 / 12 | 5.2 / 5.2 |
| Contract check | 223 / 813 | 226 / 703 | 212 / 639 | 318 / 316 |
| Same, without `unevaluatedProperties` | 192 / 576 | 185 / 553 | 169 / 506 | 234 / 234 |
| Same, without the rules on `features` | 107 / 257 | 87 / 254 | 88 / 211 | 127 / 126 |
| Feature matrix | 2.0 / 20 | 2.2 / 18 | 1.9 / 5.7 | 2.9 / 2.9 |
| ONNX, both models | 3.2 / 39 | 1.7 / 16 | 1.8 / 4.4 | 2.7 / 2.7 |
| SHAP, 32 rows | 127 / 1922 | 156 / 622 | 522 / 532 | 691 / 688 |

- With one thread each, CPU equals wall. With two ONNX threads per model, pure Python work costs
  about three times its wall time: the second thread of each session spins between batches. With
  LightGBM's default it is worse still right after SHAP.
- The rules on the 80-odd `features` are more than half of the contract check.
- Fewer threads did not make the contract check faster here. The spinning costs cores, which
  matters when the host has none to spare; that it slows the check itself is not shown.

## Checked and ruled out

| Suspect | Finding |
| --- | --- |
| Container CPU limit, throttling | No CPU limit on any container; 0 throttled periods in the run |
| Memory limit | 215 MiB mean of 512 MiB in the slow run; no OOM kill |
| Batch size, fetch settings | Batches were full (63.9 of 64) with librdkafka's defaults, so fetching keeps up |
| ONNX threads | 2 per session, but ONNX is about 1% of a batch |
| Python GC | No full (generation 2) collection during the run |

## Other load at the time

- In the sampled run another project's container averaged 78% of a core and peaked at 294%
  (`other-project-3` in `run-1.json`). Kafka averaged 211%, the scorer 423%.
- The harness adds load itself: each lag reading starts a JVM in the Kafka container. It took
  2.1-2.6 s with Kafka at 90-207% of a core before the host got busy, and it runs every 5 s during a step.
  One reading took 24 s when the host was busy.
- Later the host was about 90% busy, 0.4-1.3 GB of Windows memory was free and the VM's 2 GB swap
  was nearly full. Kafka clients timed out, the flow scorer's consumer stopped with a fatal
  "fenced" error, and ClickHouse's consumers lost their groups. The `alerts.scored` consumer
  had not rejoined 15 minutes later, so the harness refused to start the second run.

## Recommended candidate for the bottleneck fix

**Check the `raw.flows` contract with a compiled validator instead of the pure Python one**, with
the same schema files and a test that both give the same verdict on the examples and on broken
messages. Libraries to compare, with current versions checked that day: `jsonschema-rs`,
`fastjsonschema`. Nothing was installed or measured for this yet.

Of the changes the plan names, only **more scorer consumers** (up to the 6 partitions) would help,
because each has its own Python thread; it also multiplies the memory and the spinning. A larger
batch or more ONNX threads would not: the check is per message, and ONNX is about 1% of a batch.

Second, smaller candidate: `ORT_INTRA_OP_THREADS=1` and `OMP_NUM_THREADS=4`. In this bench one ONNX
thread gave 2 spinning cores back for about 1 ms more ONNX time, and 4 LightGBM threads did SHAP
with a third of the CPU in 156 instead of 127 ms. The two were not measured together.

**Decide with the real models.** The contract check does not depend on the model, but SHAP grows
with the number of trees and could overtake it.

For the real ladders: mains power, nothing else running on the host, and note the other
containers' CPU with every step. Repeat a step before believing a difference smaller than the one
between two identical runs.

## What is missing

- A second and third sampled run. The second was refused (above). Then the app containers were
  stopped for other work on this machine, so there was no scorer to measure.
- A quiet-host bench. All four settings ran on a busy host.
- The host clock speed per run: the sampler records it now, but not yet when `run-1.json` was
  taken (that file also has the sampler's earlier, shorter interval lists).

## Commands

```
uv run python -m eval.load.variance_probe --out eval/load/variance/run-1.json   # first shell
make load ARGS=--smoke                                                           # second shell

# Stage times, once per setting. Run from the repo root in Git Bash.
MSYS_NO_PATHCONV=1 docker compose --profile app run --rm --no-deps -T \
  -e OMP_NUM_THREADS=1 -e ORT_INTRA_OP_THREADS=1 -e KAFKA_GROUP_INSTANCE_ID= \
  -v "$(cygpath -m "$PWD")/eval/load/variance_bench.py:/probe/variance_bench.py:ro" \
  flow-scorer python /probe/variance_bench.py

docker compose --profile app exec -T flow-scorer cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/cpu.stat
docker inspect -f '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}' sentinelstream-flow-scorer-1
docker stats --no-stream
```
