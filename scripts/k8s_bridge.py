"""Give the Compose containers their usual names inside the kind cluster (docs/adr/0042).

The kind node joins the Compose network. For each data service that runs, the cluster gets a
Service without a selector and an EndpointSlice holding the container's address on that network, so
`kafka:9092` and the rest work in a pod as they do in Compose. Container addresses change when
Compose restarts them: run `python -m scripts.k8s bridge` again after `make up`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

PROJECT = "sentinelstream"
NAMESPACE = "sentinelstream"
KEDA_NAMESPACE = "keda"

# Port names and numbers inside the containers (docker-compose.yml).
SERVICES: dict[str, dict[str, int]] = {
    "kafka": {"internal": 9092},
    "redis": {"redis": 6379},
    "postgres": {"postgres": 5432},
    "clickhouse": {"http": 8123, "native": 9000},
    "qdrant": {"http": 6333, "grpc": 6334},
    "mlflow": {"http": 5000},
    "prometheus": {"http": 9090},
}
# Kafka answers every client with its advertised name, `kafka:9092`. KEDA's scaler reads the lag
# from its own namespace, so that short name has to exist there too.
EXTRA_NAMESPACES = {"kafka": (KEDA_NAMESPACE,)}


def addresses(inspected: list[dict[str, Any]], network: str) -> dict[str, str]:
    """Compose service -> its address on the network, for running containers (`docker inspect`)."""
    found: dict[str, str] = {}
    for container in inspected:
        service = container["Config"]["Labels"].get("com.docker.compose.service")
        attached = container["NetworkSettings"]["Networks"].get(network) or {}
        if service in SERVICES and container["State"]["Running"] and attached.get("IPAddress"):
            found[service] = attached["IPAddress"]
    return found


def manifests_for(service: str, address: str, namespace: str) -> list[dict[str, Any]]:
    labels = {
        "app.kubernetes.io/name": service,
        "app.kubernetes.io/part-of": PROJECT,
        "app.kubernetes.io/managed-by": "sentinelstream-bridge",
    }
    ports = SERVICES[service]
    return [
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": service, "namespace": namespace, "labels": labels},
            "spec": {
                "ports": [
                    {"name": name, "port": port, "targetPort": port, "protocol": "TCP"}
                    for name, port in ports.items()
                ]
            },
        },
        {
            "apiVersion": "discovery.k8s.io/v1",
            "kind": "EndpointSlice",
            "metadata": {
                "name": f"{service}-compose",
                "namespace": namespace,
                "labels": {
                    **labels,
                    "kubernetes.io/service-name": service,
                    "endpointslice.kubernetes.io/managed-by": "sentinelstream-bridge",
                },
            },
            "addressType": "IPv4",
            "endpoints": [{"addresses": [address], "conditions": {"ready": True}}],
            "ports": [
                {"name": name, "port": port, "protocol": "TCP"} for name, port in ports.items()
            ],
        },
    ]


def manifest(found: Mapping[str, str], extra: bool = True) -> dict[str, Any]:
    """One List for `kubectl apply`. `extra`: also the copies in other namespaces."""
    items: list[dict[str, Any]] = []
    for service in sorted(found):
        namespaces = (NAMESPACE, *(EXTRA_NAMESPACES.get(service, ()) if extra else ()))
        for namespace in namespaces:
            items += manifests_for(service, found[service], namespace)
    return {"apiVersion": "v1", "kind": "List", "items": items}


def render(found: Mapping[str, str], extra: bool = True) -> str:
    return json.dumps(manifest(found, extra), indent=2, sort_keys=True)
