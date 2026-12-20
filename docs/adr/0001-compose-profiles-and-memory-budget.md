# ADR 0001: Compose profiles and a memory budget per service

- Status: accepted
- Date: 2026-12-19

## Context

The full stack (Kafka, ClickHouse, Qdrant, Postgres, Redis, Prometheus, Grafana, MLflow, MinIO,
scorers, a Java correlator, agents, a gateway and a Next.js console) cannot run at once on the
development machine: a 16 GB laptop where Docker Desktop's WSL2 VM is capped at 6 GB with 2 GB of
swap. Unbounded containers make this worse. The JVM sizes its heap from the memory it sees, and
ClickHouse sizes its caches from host RAM, so a few defaults can fill the VM and cause OOM kills
that look like application bugs.

## Decision

1. Split `docker-compose.yml` into **profiles**. The stack starts with `core` (Kafka, Kafka UI, Redis,
   Postgres, ClickHouse, Qdrant) and `ops` (Prometheus, Grafana). Later services add `ml`, `app`,
   `agents` and `ui`. `make up PROFILE=core,ops` starts only what is named.
2. Every service gets a hard memory limit (`deploy.resources.limits.memory`), and memory-hungry
   runtimes are told about it:
   - Kafka: heap `-Xmx512m` inside a 900 MB limit (the rest goes to page cache and metaspace).
   - Kafka UI: heap `-Xmx256m` inside 512 MB.
   - Grafana: 512 MB.
   - ClickHouse: `max_server_memory_usage` of about 900 MB inside 1200 MB, smaller mark and
     uncompressed caches, and the always-on system log tables turned off (`query_log` stays, for
     auditing the agent layer's text-to-SQL).
   - Redis: `maxmemory 200mb` with `volatile-lru`, inside 256 MB.
3. Memory is **measured**, not guessed: `make footprint PROFILE=...` records the median idle usage
   per container in `eval/footprint/report.md`.
4. Every port binds to `127.0.0.1`, so nothing in the dev stack is reachable from the network.

Initial limits: `core` 3,508 MB in total, `ops` 768 MB. Both fit in the 6 GB VM with headroom
for the scorers. Measured idle use is in `eval/footprint/report.md`.

**Revision (same day, after the first measurement).** The first limits were Kafka UI 400 MB and
Grafana 256 MB. Measured idle use was 338 MB and 235 MB, which is 85% and 92% of those limits, so
either would have been OOM-killed under real use. Both limits were raised (Kafka UI to 512 MB,
Grafana to 384 MB) and the footprint was measured again. Grafana then used 293 MB, 76% of 384 MB,
because Go's garbage collector lets the heap grow into the room it has, so it was raised once more
to 512 MB. Rule kept from this: idle use above about 75% of a limit means the limit is too
tight.

## Alternatives considered

- **One Compose file, no profiles.** Simplest, but forces everything up together. Rejected.
- **Several Compose files (`-f a.yml -f b.yml`).** Works, but the commands are longer and it is
  easy to forget a file. Profiles do the same job inside one file.
- **Kubernetes (kind) from day one.** The Kubernetes/KEDA deployment needs it, but a kind node adds roughly 1 GB of
  overhead and slows the edit-run loop. Compose stays the development environment.
- **Raising the VM to 8–10 GB.** Possible, and the user can do it in `.wslconfig`, but designing
  for 6 GB keeps the project runnable on other people's laptops.

## Consequences

- A service killed at its limit shows as `OOMKilled` in `docker inspect`, which is clearer than
  the whole VM swapping.
- The limits are tight on purpose. Load tests may need higher limits for Kafka and
  ClickHouse; that change must come with a re-measured footprint.
- A local 7–8B Ollama model (about 5 GB) cannot run next to `core`. The agent layer uses a hosted model or
  a model of 3B or smaller.
