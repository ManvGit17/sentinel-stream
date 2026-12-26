# ADR 0045: CI builds images always, publishes on purpose, and tests the chart on kind

- Status: accepted
- Date: 2026-12-25

## Context

The repository is public. Anything CI pushes to a registry is public at once and is a release in the
eyes of whoever finds it. But a Dockerfile that only builds on one laptop is not worth much either.

## Decision

- **`ci-images.yml` builds all five images on every pull request and every push to `main`**, with
  the GitHub Actions cache.
- **It publishes to GHCR only for a `v*` tag or a manual run.** A separate job does it, and only that
  job may write packages. A test checks both.
- **`ci-kind.yml` installs the chart on a real kind cluster** for pull requests to `main` and on
  demand: Kafka in Compose, the bridge, one flow scorer, `helm test`, then five flows in and five
  alerts out within 30 seconds.
- **The smoke test uses the unit tests' stub models** from a folder (`MODEL_SOURCE=dir`). The
  trained and stand-in bundles are not in git, and MLflow and 390 MB of data would only slow it down.
- **Same tools as locally**: `make k8s-tools` and the `scripts/k8s.py` commands. No KEDA in CI: scaling
  takes minutes and is measured by `make k8s-scale-demo`.
- **Actions in the two workflows are pinned to commit SHAs**, with the tag in a comment: a tag can be
  moved, a commit cannot.

## Alternatives considered

- **Pushing an image for every commit on `main`**: convenient for a deployment that follows `main`,
  but there is none, and it publishes without anyone deciding to.
- **Linting the chart only**: does not catch a wrong user id, a read-only path or a missing setting.

## Consequences

- The workflows have not run yet: that needs a push. Their YAML, pins and publishing rules are
  unit-tested, and the smoke test's steps can be run on a laptop.
- `ci-compose.yml` still builds the Compose images, so some builds happen twice.
- Updating an action means changing the SHA and the comment together.

## Update 2026-12-26: which changes run which checks

- **`ci-python` runs on every push and pull request**, without a path filter: its tests read
  prompts, YAML, Compose, Dockerfiles, workflows and migrations from almost every folder, so any
  list of paths left some of those changes untested.
- **`ci-compose` also runs for changes to the investigator, the RAG package and their
  dependencies**, builds the `app`, `agents` and `ui` images, and has 20 minutes.
