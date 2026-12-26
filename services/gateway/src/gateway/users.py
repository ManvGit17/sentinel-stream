"""Local users: argon2id hashes in gateway.users, and the two accounts of `make gateway-users`."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sentinel_common.settings import refuse_placeholders

from gateway.db import Store

SEEDED = {"analyst": "GATEWAY_ANALYST_PASSWORD", "admin": "GATEWAY_ADMIN_PASSWORD"}
_hasher = PasswordHasher()  # argon2id with the library's defaults
# Each hash takes 64 MiB and the container has 256 MiB, so only this many run at once.
HASHES_AT_ONCE = 2


class Busy(Exception):
    """All hash slots are taken; the login is refused at once instead of waiting with its memory."""


class HashSlots:
    def __init__(self, size: int = HASHES_AT_ONCE) -> None:
        self._free = size

    @contextmanager
    def take(self) -> Iterator[None]:
        # One event loop, and no await between the test and the count: no lock is needed.
        if self._free <= 0:
            raise Busy
        self._free -= 1
        try:
            yield
        finally:
            self._free += 1


@dataclass(frozen=True)
class User:
    username: str
    role: str


# Verified when the user does not exist, so both failures take the same time.
_DUMMY_HASH = _hasher.hash("not a password of anyone")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _matches(stored: str, password: str) -> bool:
    try:
        return _hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


async def authenticate(store: Store, username: str, password: str, slots: HashSlots) -> User | None:
    """The user, or None for an unknown name, a wrong password or a disabled account.

    Raises Busy when every hash slot is taken, whether or not the name exists.
    """
    row = await store.get_user(username)
    stored = str(row["password_hash"]) if row else _DUMMY_HASH
    with slots.take():
        matches = await asyncio.to_thread(_matches, stored, password)
        if row is None or not matches or row["disabled"]:
            return None
        if _hasher.check_needs_rehash(stored):
            fresh = await asyncio.to_thread(hash_password, password)
            await store.set_password_hash(username, fresh)
    return User(username, str(row["role"]))


async def seed(store: Store, env: Mapping[str, str]) -> list[str]:
    """Create or update the two local users from .env. Returns their names, never a password."""
    missing = [name for name in SEEDED.values() if not env.get(name)]
    if missing:
        raise ValueError(f"not set: {', '.join(missing)}; run `make env`")
    refuse_placeholders(env, *SEEDED.values())
    for username, variable in SEEDED.items():
        await store.upsert_user(username, hash_password(env[variable]), username)
    return list(SEEDED)
