"""Session cookie (JWT), roles, the CSRF header and the login rate limit (docs/adr/0033)."""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

import jwt
from fastapi import HTTPException, Request, Response

COOKIE = "ss_session"
CSRF_HEADER = "x-sentinel-request"
ALGORITHM = "HS256"
LIFETIME_S = 30 * 60
REFRESH_BELOW_S = 10 * 60
LEEWAY_S = 10
MAX_FAILURES = 5
WINDOW_S = 15 * 60
LOGIN_BUCKETS = 4096  # the most counters the limiter keeps in Redis


@dataclass(frozen=True)
class Session:
    username: str
    role: str
    jti: str
    expires_at: int


class Sessions:
    def __init__(self, redis: Any, secret: str, *, secure: bool) -> None:
        self._redis = redis
        self._secret = secret
        self._secure = secure

    def token(
        self, username: str, role: str, *, now: float | None = None, jti: str | None = None
    ) -> str:
        issued = int(time.time() if now is None else now)
        claims = {
            "sub": username,
            "role": role,
            "iat": issued,
            "exp": issued + LIFETIME_S,
            "jti": jti or uuid.uuid4().hex,
        }
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM)

    def set_cookie(
        self, response: Response, username: str, role: str, jti: str | None = None
    ) -> None:
        response.set_cookie(
            COOKIE,
            self.token(username, role, jti=jti),
            max_age=LIFETIME_S,
            path="/",
            httponly=True,
            samesite="strict",
            secure=self._secure,
        )

    def clear_cookie(self, response: Response) -> None:
        response.delete_cookie(
            COOKIE, path="/", httponly=True, samesite="strict", secure=self._secure
        )

    def decode(self, token: str) -> Session | None:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                leeway=LEEWAY_S,
                options={"require": ["sub", "role", "iat", "exp", "jti"]},
            )
        except jwt.InvalidTokenError:
            return None
        return Session(claims["sub"], claims["role"], claims["jti"], int(claims["exp"]))

    async def revoked(self, session: Session) -> bool:
        return bool(await self._redis.exists(f"gw:deny:{session.jti}"))

    async def revoke(self, session: Session) -> None:
        """End the login: every copy of it has this token id (docs/adr/0033)."""
        # A renewed copy can outlive the token that logs out, so keep it for a whole lifetime.
        await self._redis.set(f"gw:deny:{session.jti}", "1", ex=LIFETIME_S + LEEWAY_S)

    async def read(self, request: Request) -> Session | None:
        token = request.cookies.get(COOKIE)
        session = self.decode(token) if token else None
        if session is None or await self.revoked(session):
            return None
        return session


class LoginLimiter:
    """At most MAX_FAILURES failures per user and address in one window.

    An attempt is counted before the password is checked, so parallel requests cannot pass the
    limit; a correct login gives its attempt back.

    The counters are at most `buckets` Redis keys, so made-up names cannot grow them without
    limit; two names that fall into the same bucket share a count.
    """

    def __init__(self, redis: Any, buckets: int = LOGIN_BUCKETS) -> None:
        self._redis = redis
        self._buckets = buckets

    def _key(self, username: str, address: str) -> str:
        digest = hashlib.blake2b(f"{username}\0{address}".encode(), digest_size=4).digest()
        return f"gw:login:{int.from_bytes(digest) % self._buckets}"

    async def attempt(self, username: str, address: str) -> int:
        """Count this attempt. Seconds to wait if it is one too many, else 0."""
        key = self._key(username, address)
        async with self._redis.pipeline(transaction=True) as pipe:
            # SET NX first: a counter can never exist without an expiry.
            pipe.set(key, 0, ex=WINDOW_S, nx=True)
            pipe.incr(key)
            pipe.ttl(key)
            _, count, ttl = await pipe.execute()
        return 0 if int(count) <= MAX_FAILURES else max(1, int(ttl))

    async def succeeded(self, username: str, address: str) -> None:
        """Give back the attempt of a correct login, or of one whose password was not checked."""
        key = self._key(username, address)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(key, 0, ex=WINDOW_S, nx=True)
            pipe.decr(key)
            await pipe.execute()


async def current(request: Request, session: Session) -> Session | None:
    """The session with the account's role as it is now; None if it is disabled or gone."""
    row = await request.app.state.deps.store.get_user(session.username)
    if row is None or row["disabled"]:
        return None
    return replace(session, role=str(row["role"]))


def require(*roles: str) -> Callable[[Request, Response], Awaitable[Session]]:
    """A dependency: 401 without a session, 403 for the wrong role, and the sliding refresh.

    The account is read on every request, so disabling it takes effect on the next one.
    """

    async def dependency(request: Request, response: Response) -> Session:
        sessions: Sessions = request.app.state.sessions
        session = await sessions.read(request)
        if session is not None:
            session = await current(request, session)
        if session is None:
            raise HTTPException(401, "not logged in")
        if session.role not in roles:
            raise HTTPException(403, "your role does not allow this")
        if session.expires_at - time.time() < REFRESH_BELOW_S:
            sessions.set_cookie(response, session.username, session.role, session.jti)
        return session

    return dependency


any_user = require("analyst", "admin")
admin_only = require("admin")
