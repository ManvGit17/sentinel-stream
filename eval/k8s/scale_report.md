# KEDA scaling demo: the flow scorer follows its consumer lag

Written by `eval/k8s/scale_demo.py` on 2026-12-25; do not edit by hand. Command: `make k8s-scale-demo`, after `make up PROFILE=core,ml,ops`, `make k8s-up`, `make k8s-images` and `make k8s-install`.

One run on one laptop, with stand-in models (dryrun-flow-ae@3, dryrun-flow-clf@3). It shows that the scaling works; the times depend on this machine and are not a benchmark.

Load: 100 events/s for 60 s, then 2000 offered for 180 s (227,071 sent, 1138/s), then nothing.

## What happened

| Step | Measured |
| --- | --- |
| First scale-up | 17 s before the high load, during the low load |
| Most replicas | 6 (6 ready) |
| High load to most replicas | 60 s |
| High load to all of them ready | 87 s |
| Highest lag | 186,111 messages |
| Load end to lag at or under 100 | 378 s |
| Drain rate after the load | 484/s |
| Load end to one replica | 443 s |
| Lag drained to one replica | 64 s |
| Container restarts | 0 |

Samples are about 15 s apart, so each time is that coarse.

## Rebalancing

Every rebalance was cooperative: no running member lost all its partitions. From the `REBALANCE` lines during the run of 6 pods: 22 assignments, 11 revocations and 0 losses. 6 revocations left the member with other partitions, 0 took everything from a member that carried on, and 5 were a pod's own shutdown.

## Replica changes

Seconds from the start; the high load ran from 72 to 272. `Wanted` is the HPA's desired count.

| Second | Replicas | Ready | Wanted | Lag |
| --- | --- | --- | --- | --- |
| 0 | 1 | 1 | 1 | 0 |
| 55 | 2 | 1 | 2 | 1091 |
| 72 | 3 | 2 | 3 | 3471 |
| 98 | 3 | 3 | 3 | 32819 |
| 133 | 6 | 3 | 6 | 54502 |
| 159 | 6 | 6 | 6 | 73999 |
| 706 | 4 | 4 | 4 | 0 |
| 715 | 1 | 1 | 1 | 0 |

## Memory and CPU during the run

`docker stats`. The kind node holds the control plane, KEDA and every pod.

| Container | Mean MiB | Max MiB | Mean CPU % | Max CPU % |
| --- | --- | --- | --- | --- |
| sentinelstream-control-plane | 2640.0 | 2860.0 | 1431.4 | 2267.14 |
| sentinelstream-kafka-1 | 609.0 | 748.3 | 229.2 | 621.47 |
| sentinelstream-clickhouse-1 | 135.7 | 169.8 | 28.7 | 277.37 |
| sentinelstream-mlflow-1 | 64.6 | 80.2 | 9.6 | 139.61 |
| sentinelstream-prometheus-1 | 113.5 | 119.4 | 5.3 | 63.05 |
| sentinelstream-grafana-1 | 284.5 | 296.6 | 10.9 | 168.88 |

All containers on the VM together: at most 4,416 MiB of 5,923.

## Scaler settings

Replicas 1 to 6, 500 messages of lag per replica, read every 10 s, scale-down after 60 s of a lower wish.
