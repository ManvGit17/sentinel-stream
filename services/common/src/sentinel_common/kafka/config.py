"""Client settings shared by every producer and consumer."""

from __future__ import annotations


def connection_config(bootstrap: str) -> dict[str, str]:
    config = {"bootstrap.servers": bootstrap}
    # Compose publishes ports on 127.0.0.1 only. Without this, librdkafka tries ::1 for
    # "localhost" first and loses seconds, or a request times out.
    if bootstrap.startswith("localhost:"):
        config["broker.address.family"] = "v4"
    return config
