"""Partition keys for the raw topics (ADR 0004)."""

from __future__ import annotations

from hashlib import blake2b


def _hash64(text: str) -> str:
    return blake2b(text.encode("utf-8", "replace"), digest_size=8).hexdigest()


def flow_id(src_ip: str, src_port: int, dst_ip: str, dst_port: int, proto: int) -> str:
    """16 hex chars for a 5-tuple. Directional: A->B and B->A get different ids."""
    return _hash64(f"{src_ip}|{src_port}|{dst_ip}|{dst_port}|{proto}")


def log_key(host: str, line: str) -> str:
    return _hash64(f"{host}|{line}")
