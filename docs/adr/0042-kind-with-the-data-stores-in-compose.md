# ADR 0042: App services on kind, Kafka and the data stores in Compose

- Status: accepted
- Date: 2026-12-25

## Context

The app services should run on Kubernetes, so that they can scale on their own backlog. Docker's VM
has 6 GB. Kafka alone uses about 500 MiB, and an operator-managed broker in the cluster would come
on top of the ClickHouse, Postgres, Qdrant and MLflow that the services need anyway.

## Decision

- **Only the app services run in the cluster**, from a Helm chart (`deploy/helm/sentinelstream`).
  Kafka and the data stores stay in Compose, with their data. The chart contains no broker and no
  database, and expects Services with the usual names in its namespace.
- **The bridge** (`scripts/k8s_bridge.py`): the kind node joins the Compose network, and each data
  service gets a Service without a selector plus an EndpointSlice with the container's address. So
  `kafka:9092`, which is also the name Kafka advertises to its clients, works in a pod as it does in
  Compose, and no service needs a different setting.
- **Kafka is bridged into KEDA's namespace too.** KEDA's scaler reads the lag itself, and after the
  first connection it follows the advertised name `kafka:9092`, which must resolve where KEDA runs.
- **Kubernetes 1.36, not kind's default of 1.37.** KEDA 2.21 is tested on 1.34 to 1.36. The node
  image is pinned by digest and kubectl has the same version.
- **The tools are local to the repo**: `make k8s-tools` puts pinned kind, Helm and kubectl in
  `.tools/bin` after checking their published SHA-256. The kubeconfig is in `.tools/` as well, so
  the user's own is not touched.
- **Secrets** go from `.env` to a Kubernetes Secret over stdin. The chart only knows its name.
- **Pods**: numeric non-root user, read-only root filesystem, no capabilities, memory limits no
  higher than in Compose, probes on `/healthz` (the console has none, so its login page).
  Service links are off: a Service called `clickhouse` would otherwise set `CLICKHOUSE_PORT` to
  a `tcp://` address, which the services read as a port number.

## Alternatives considered

- **Strimzi**: the usual way to run Kafka on Kubernetes, but its operator and a second broker do not
  fit next to `core`, and the demo is about scaling the consumers, not about operating Kafka.
- **ExternalName Services**: they need a DNS name the cluster can resolve, and Compose's names exist
  only in Docker's own DNS.
- **`host.docker.internal`**: Kafka's external listener advertises `localhost:9094`, which inside a
  pod is the pod.

## Not done

- **A pcap adapter and a syslog listener**: they need a flow meter and new contracts. The input
  stays the replayer, and the models are trained on lab traffic from 2017.
- **Self-hosted Langfuse** (memory) and **a cloud deployment** (cost).
- The correlator, the gateway and the console have templates that are linted and rendered
  (`values-all.yaml`) but were not run on the cluster.

## Consequences

- Container addresses change when Compose restarts. `make k8s-bridge` repeats the bridge, and
  `make k8s-status` shows from inside a pod whether each service answers.
- The Compose profiles `app` and `agents` must be down while the chart is installed: both copies
  would join the same consumer groups. `make k8s-install` refuses otherwise.
- The Compose Prometheus scrapes only the investigator on kind, through a node port. The scorers'
  panels are empty while the scorers run there: a node port reaches one replica at random, which
  would mix up their counters.
- This is a development set-up: one node, no TLS, no network policies.
