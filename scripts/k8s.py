"""The local Kubernetes deployment (docs/adr/0042): kind for the app services, Compose for the rest.

  python -m scripts.k8s up            # cluster, KEDA and the bridge to the Compose containers
  python -m scripts.k8s bridge        # only the bridge: after `make up`, addresses change
  python -m scripts.k8s load-images   # build the images the demo runs and load them into kind
  python -m scripts.k8s install       # the Secret from .env, then the chart
  python -m scripts.k8s status        # pods, ScaledObjects, HPAs and a connection check from a pod
  python -m scripts.k8s test          # helm test: GET /healthz on every enabled service
  python -m scripts.k8s lint          # helm lint and helm template for every values file
  python -m scripts.k8s down          # delete the kind cluster; Compose is untouched

Uses the pinned binaries in .tools/bin (`make k8s-tools`) and a kubeconfig of its own, so the
user's ~/.kube/config is never touched. Secret values go to kubectl over stdin and are not printed.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scripts import k8s_bridge
from scripts.ch_migrate import read_env
from scripts.k8s_bridge import KEDA_NAMESPACE, NAMESPACE, PROJECT
from scripts.k8s_tools import path_of

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / ".tools"
CLUSTER = "sentinelstream"
NODE = f"{CLUSTER}-control-plane"
CHART = ROOT / "deploy" / "helm" / "sentinelstream"
CLUSTER_CONFIG = ROOT / "deploy" / "kind" / "cluster.yaml"
KEDA_VALUES = ROOT / "deploy" / "kind" / "keda-values.yaml"
KEDA_VERSION = "2.21.2"
KEDA_REPO = "https://kedacore.github.io/charts"
RELEASE = "sentinelstream"
VALUES = ("values", "values-kind", "values-ci", "values-all")
SECRET = "sentinelstream-env"  # noqa: S105  (its name, not its value)
SECRET_KEYS = (
    "POSTGRES_DB", "POSTGRES_INVESTIGATOR_PASSWORD", "POSTGRES_GATEWAY_PASSWORD",
    "CLICKHOUSE_DB",
    "CLICKHOUSE_AGENT_PASSWORD", "CLICKHOUSE_GATEWAY_PASSWORD",
    "AGENT_QUARANTINE_KEY", "GATEWAY_JWT_SECRET",
    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_PROJECT_ID",
)  # fmt: skip
MODEL_SETTINGS = {
    "FLOW_CLF_MODEL": "models.flowClf",
    "FLOW_AE_MODEL": "models.flowAe",
    "LOG_CLF_MODEL": "models.logClf",
    "MODEL_ALIAS": "models.alias",
}
# Compose service -> image: what the local demo runs in kind.
DEMO_IMAGES = {
    "flow-scorer": "sentinelstream/scorers:dev",
    "agent-service": "sentinelstream/agent-service:dev",
}
# Their Compose copies are in the same consumer groups, so both may not run at once.
CONFLICTS = ("flow-scorer", "log-scorer", "agent-service")
NEEDED = ("kafka", "redis", "postgres", "clickhouse", "qdrant", "mlflow", "prometheus")


def environment() -> dict[str, str]:
    helm = TOOLS / "helm"
    return {
        **os.environ,
        "KUBECONFIG": str(TOOLS / "kubeconfig"),
        "HELM_CACHE_HOME": str(helm / "cache"),
        "HELM_CONFIG_HOME": str(helm / "config"),
        "HELM_DATA_HOME": str(helm / "data"),
    }


def run(
    args: Sequence[str], *, stdin: str | None = None, capture: bool = False, check: bool = True
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        list(args),
        cwd=ROOT,
        env=environment(),
        input=stdin,
        capture_output=capture,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if check and result.returncode != 0:
        if capture:
            sys.stderr.write(result.stderr)
        raise SystemExit(f"{Path(args[0]).stem} {args[1]} failed (exit {result.returncode})")
    return result


def tool(name: str, *args: str, **options: Any) -> subprocess.CompletedProcess[str]:
    binary = path_of(name)
    if not binary.exists():
        raise SystemExit(f"{name} is not installed; run `make k8s-tools`")
    return run([str(binary), *args], **options)


def kubectl(*args: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return tool("kubectl", *args, **options)


def compose_containers() -> list[dict[str, Any]]:
    """`docker inspect` of this project's running containers."""
    label = f"label=com.docker.compose.project={PROJECT}"
    ids = run(["docker", "ps", "-q", "--filter", label], capture=True).stdout.split()
    if not ids:
        return []
    rows: list[dict[str, Any]] = json.loads(run(["docker", "inspect", *ids], capture=True).stdout)
    return rows


def running_services(containers: list[dict[str, Any]]) -> set[str]:
    return {c["Config"]["Labels"].get("com.docker.compose.service", "") for c in containers}


def network() -> str:
    names = run(
        [
            *("docker", "network", "ls", "--format", "{{.Name}}"),
            *("--filter", f"label=com.docker.compose.project={PROJECT}"),
        ],
        capture=True,
    ).stdout.split()
    if len(names) != 1:
        raise SystemExit(f"expected one Compose network, found {names}; run `make up` first")
    return names[0]


def cluster_exists() -> bool:
    return CLUSTER in tool("kind", "get", "clusters", capture=True).stdout.split()


def bridge() -> None:
    name = network()
    node = json.loads(run(["docker", "inspect", NODE], capture=True).stdout)[0]
    if name not in node["NetworkSettings"]["Networks"]:
        run(["docker", "network", "connect", name, NODE])
    found = k8s_bridge.addresses(compose_containers(), name)
    if "kafka" not in found:
        raise SystemExit("the kafka container is not running; run `make up PROFILE=core,ml,ops`")
    ensure_namespace()  # `bridge` also runs on its own, on a cluster `up` did not make
    keda = kubectl("get", "namespace", KEDA_NAMESPACE, capture=True, check=False).returncode == 0
    kubectl("apply", "-f", "-", stdin=k8s_bridge.render(found, extra=keda), capture=True)
    print(f"bridge: {', '.join(sorted(found))}")
    if missing := [s for s in k8s_bridge.SERVICES if s not in found]:
        print(f"not running in Compose, so not bridged: {', '.join(missing)}")


def ensure_namespace() -> None:
    body = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}
    kubectl("apply", "-f", "-", stdin=json.dumps(body), capture=True)


def up() -> None:
    running = running_services(compose_containers())
    if missing := [s for s in NEEDED if s not in running]:
        raise SystemExit(f"not running: {', '.join(missing)}; run `make up PROFILE=core,ml,ops`")
    if cluster_exists():
        print(f"kind cluster {CLUSTER} already exists")
    else:
        (ROOT / "data" / "models").mkdir(parents=True, exist_ok=True)
        tool("kind", "create", "cluster", "--config", str(CLUSTER_CONFIG), "--wait", "120s")
    tool(
        "helm", "upgrade", "--install", "keda", "keda", "--repo", KEDA_REPO,
        "--version", KEDA_VERSION, "--namespace", KEDA_NAMESPACE, "--create-namespace",
        "--values", str(KEDA_VALUES), "--hide-notes", "--wait", "--timeout", "5m",
    )  # fmt: skip
    bridge()


def load_images() -> None:
    run(["docker", "compose", "--profile", "*", "build", *DEMO_IMAGES])
    tool("kind", "load", "docker-image", *DEMO_IMAGES.values(), "--name", CLUSTER)


def secret_manifest(env: dict[str, str]) -> str:
    data = {k: base64.b64encode(env[k].encode()).decode() for k in SECRET_KEYS if env.get(k)}
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": SECRET, "namespace": NAMESPACE},
            "type": "Opaque",
            "data": data,
        }
    )


def install(values: str = "values-kind") -> None:
    if clash := sorted(running_services(compose_containers()) & set(CONFLICTS)):
        raise SystemExit(
            f"running in Compose: {', '.join(clash)}. They share consumer groups with the kind "
            f'copies; stop them first: docker compose --profile "*" stop {" ".join(clash)}'
        )
    env = read_env()
    # Server-side apply: a client-side one would copy the data into an annotation.
    kubectl(
        *("apply", "--server-side", "--force-conflicts", "-f", "-"),
        stdin=secret_manifest(env),
        capture=True,
    )
    settings: list[str] = []
    for name, value in MODEL_SETTINGS.items():
        if env.get(name):
            settings += ["--set-string", f"{value}={env[name]}"]
    tool(
        "helm", "upgrade", "--install", RELEASE, str(CHART), "--namespace", NAMESPACE,
        "--values", str(CHART / f"{values}.yaml"), *settings, "--wait", "--timeout", "5m",
    )  # fmt: skip


CHECK = """
import socket, sys, urllib.request
bad = 0
for target in sys.argv[1:]:
    try:
        if target.startswith("http"):
            urllib.request.urlopen(target, timeout=5).read(1)
        else:
            host, port = target.split(":")
            socket.create_connection((host, int(port)), timeout=5).close()
        print("ok    ", target)
    except Exception as error:
        bad = 1
        print("FAILED", target, type(error).__name__, error)
sys.exit(bad)
"""
CHECK_TARGETS = (
    "kafka:9092", "redis:6379", "postgres:5432", "http://clickhouse:8123/ping",
    "http://qdrant:6333/readyz", "http://mlflow:5000/health", "http://prometheus:9090/-/ready",
)  # fmt: skip


def bridge_answers(quiet: bool = False) -> bool:
    """Connect to every bridged service from inside the first flow-scorer pod."""
    result = kubectl(
        *("exec", "-n", NAMESPACE, "flow-scorer-0", "--", "python", "-c", CHECK),
        *CHECK_TARGETS,
        capture=True,
        check=False,
    )
    if not quiet:
        ended = f"kubectl exec ended with exit {result.returncode} and no output\n"
        print(result.stdout or result.stderr or ended, end="")
    return result.returncode == 0


def problems(pods: dict[str, Any], scaled: dict[str, Any]) -> list[str]:
    """What is not Ready, from `kubectl get -o json` of the pods and the ScaledObjects."""
    found = []
    for kind, listing in (("pod", pods), ("ScaledObject", scaled)):
        for item in listing["items"]:
            ready = [
                c for c in item.get("status", {}).get("conditions", []) if c["type"] == "Ready"
            ]
            if any(c.get("reason") == "PodCompleted" for c in ready):
                continue  # a finished helm test
            if not ready or ready[0]["status"] != "True":
                found.append(f"{kind} {item['metadata']['name']} is not Ready")
    return found


def status() -> int:
    kubectl("get", "pods", "-n", NAMESPACE, "-o", "wide")
    kubectl("get", "pods", "-n", KEDA_NAMESPACE)
    kubectl("get", "scaledobject,hpa", "-n", NAMESPACE)
    listings = [
        json.loads(kubectl("get", kind, "-n", NAMESPACE, "-o", "json", capture=True).stdout)
        for kind in ("pods", "scaledobjects")
    ]
    print("\nfrom inside flow-scorer-0:")
    reachable = bridge_answers()
    found = problems(listings[0], listings[1])
    if not reachable:
        found.append("the bridge check failed; run `python -m scripts.k8s bridge`")
    for line in found:
        print(line)
    print("status: " + ("NOT READY" if found else "ready"))
    return 1 if found else 0


def test() -> None:
    tool("helm", "test", RELEASE, "--namespace", NAMESPACE, "--logs", "--timeout", "2m")


def lint() -> None:
    for name in VALUES:
        values = str(CHART / f"{name}.yaml")
        tool("helm", "lint", str(CHART), "--strict", "--quiet", "--values", values)
        rendered = tool(
            *("helm", "template", RELEASE, str(CHART), "--namespace", NAMESPACE),
            *("--values", values),
            capture=True,
        ).stdout
        kinds = sum(line.startswith("kind: ") for line in rendered.splitlines())
        print(f"{name}.yaml: lint passed, {kinds} objects rendered")


def down() -> None:
    tool("kind", "delete", "cluster", "--name", CLUSTER)


COMMANDS = {
    "up": up, "bridge": bridge, "load-images": load_images, "install": install,
    "status": status, "test": test, "lint": lint, "down": down,
}  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("--values", choices=VALUES, default="values-kind", help="for install")
    args = parser.parse_args(argv)
    if args.command == "install":
        install(args.values)
        return 0
    return COMMANDS[args.command]() or 0


if __name__ == "__main__":
    sys.exit(main())
