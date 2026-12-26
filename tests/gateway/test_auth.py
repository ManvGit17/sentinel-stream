"""Login, the cookie, the rate limit, roles and the CSRF header."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from gateway import app as gateway_app
from gateway import users
from gateway.auth import COOKIE, LIFETIME_S, WINDOW_S, LoginLimiter, Sessions
from gateway.config import Config
from gateway.users import HashSlots
from investigator.config import ROOT
from investigator.config import Config as InvestigatorConfig
from sentinel_common.settings import PLACEHOLDER

from tests.gateway import fakes


def test_login_sets_an_http_only_strict_cookie() -> None:
    app = fakes.build()
    response = app.login()
    assert response.status_code == 200 and response.json() == {
        "username": "analyst",
        "role": "analyst",
    }
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert "secure" not in cookie
    assert app.client.get("/me").json()["username"] == "analyst"


def test_unknown_user_wrong_password_and_disabled_look_the_same() -> None:
    app = fakes.build()
    app.store.users["admin"]["disabled"] = True
    answers = [
        app.login("nobody"),
        app.login("analyst", "wrong"),
        app.login("admin"),
    ]
    assert {r.status_code for r in answers} == {401}
    assert len({r.text for r in answers}) == 1


def test_five_failures_block_the_sixth_even_with_the_right_password() -> None:
    app = fakes.build()
    for _ in range(5):
        assert app.login("analyst", "wrong").status_code == 401
    blocked = app.login()
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0


def test_parallel_wrong_logins_reach_the_password_check_at_most_five_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = 0

    async def slow_authenticate(*args: object) -> None:
        nonlocal checks
        checks += 1
        await asyncio.sleep(0.05)

    monkeypatch.setattr(gateway_app, "authenticate", slow_authenticate)
    app = fakes.build()

    async def spray() -> list[int]:
        transport = httpx.ASGITransport(app=app.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            body = {"username": "analyst", "password": "wrong"}
            answers = await asyncio.gather(
                *(client.post("/auth/login", json=body, headers=fakes.HEADERS) for _ in range(20))
            )
        return [a.status_code for a in answers]

    codes = asyncio.run(spray())
    assert checks <= 5
    assert codes.count(401) <= 5 and codes.count(429) >= 15


def test_correct_logins_do_not_use_up_the_attempts() -> None:
    app = fakes.build()
    for _ in range(5):
        assert app.login().status_code == 200
    assert app.login().status_code == 200


def test_every_login_counter_has_an_expiry() -> None:
    app = fakes.build()
    app.login("analyst", "wrong")
    app.login()

    async def ttls() -> list[int]:
        return [await app.redis.ttl(key) for key in await app.redis.keys("gw:login:*")]

    assert all(0 < ttl <= WINDOW_S for ttl in asyncio.run(ttls()))


def test_a_missing_tampered_or_expired_token_is_refused() -> None:
    app = fakes.build()
    assert app.client.get("/me").status_code == 401
    sessions = Sessions(app.redis, fakes.SECRET, secure=False)
    expired = sessions.token("analyst", "analyst", now=time.time() - LIFETIME_S - 60)
    other = Sessions(app.redis, "another-secret-" + "y" * 40, secure=False)
    for token in (expired, other.token("analyst", "admin"), "not-a-token"):
        app.client.cookies.set(COOKIE, token)
        assert app.client.get("/me").status_code == 401


def test_a_nearly_expired_session_gets_a_new_cookie() -> None:
    app = fakes.build()
    sessions = Sessions(app.redis, fakes.SECRET, secure=False)
    app.client.cookies.set(COOKIE, sessions.token("analyst", "analyst"))
    assert "set-cookie" not in app.client.get("/me").headers
    app.client.cookies.clear()
    old = sessions.token("analyst", "analyst", now=time.time() - LIFETIME_S + 300)
    app.client.cookies.set(COOKIE, old)
    response = app.client.get("/me")
    assert response.status_code == 200 and COOKIE in response.headers["set-cookie"]


def test_logout_denylists_the_token() -> None:
    app = fakes.build()
    app.login()
    token = app.client.cookies.get(COOKIE)
    assert app.client.post("/auth/logout", headers=fakes.HEADERS).status_code == 204
    app.client.cookies.set(COOKIE, token or "")
    assert app.client.get("/me").status_code == 401


def test_logout_ends_every_copy_of_a_renewed_session() -> None:
    app = fakes.build()
    sessions = Sessions(app.redis, fakes.SECRET, secure=False)
    old = sessions.token("analyst", "analyst", now=time.time() - LIFETIME_S + 300)
    app.client.cookies.set(COOKIE, old)
    renewed = app.client.get("/me").cookies.get(COOKIE)
    assert renewed and renewed != old
    for token in (old, renewed):
        app.client.cookies.clear()
        app.client.cookies.set(COOKIE, token)
        assert app.client.post("/auth/logout", headers=fakes.HEADERS).status_code in (204, 401)
    for token in (old, renewed):
        app.client.cookies.clear()
        app.client.cookies.set(COOKIE, token)
        assert app.client.get("/me").status_code == 401


def test_logging_out_with_an_old_copy_ends_the_renewed_one() -> None:
    app = fakes.build()
    sessions = Sessions(app.redis, fakes.SECRET, secure=False)
    old = sessions.token("analyst", "analyst", now=time.time() - LIFETIME_S + 300)
    app.client.cookies.set(COOKIE, old)
    renewed = app.client.get("/me").cookies.get(COOKIE) or ""
    app.client.cookies.clear()
    app.client.cookies.set(COOKIE, old)
    assert app.client.post("/auth/logout", headers=fakes.HEADERS).status_code == 204
    app.client.cookies.clear()
    app.client.cookies.set(COOKIE, renewed)
    assert app.client.get("/me").status_code == 401

    async def ttl() -> int:
        return max([int(await app.redis.ttl(key)) for key in await app.redis.keys("gw:deny:*")])

    # The renewed copy outlives the token that logged out, so the entry must too.
    assert asyncio.run(ttl()) >= LIFETIME_S


@pytest.mark.parametrize("path", ["/docs", "/openapi.json", "/redoc"])
def test_the_api_description_is_off_by_default(path: str) -> None:
    assert fakes.build().client.get(path).status_code == 404


def test_the_api_description_can_be_turned_on() -> None:
    app = fakes.build(docs=True)
    assert app.client.get("/docs").status_code == 200
    assert app.client.get("/openapi.json").status_code == 200
    assert app.client.get("/redoc").status_code == 404


@pytest.mark.parametrize(("value", "docs"), [("", False), ("false", False), ("TRUE", True)])
def test_gateway_docs_is_read_from_the_environment(value: str, docs: bool) -> None:
    env = {"GATEWAY_JWT_SECRET": fakes.SECRET, "GATEWAY_DOCS": value}
    assert Config.from_env(env).docs is docs


POSTS = [
    "/auth/login",
    "/auth/logout",
    f"/incidents/{fakes.INCIDENT}/decision",
    f"/incidents/{fakes.INCIDENT}/followups",
    f"/admin/incidents/{fakes.INCIDENT}/requeue",
]


@pytest.mark.parametrize("path", POSTS)
def test_every_post_needs_the_request_header(path: str) -> None:
    app = fakes.build()
    app.login()
    response = app.client.post(path, json={})
    assert response.status_code == 403 and "header" in response.json()["detail"]


def test_a_cross_origin_preflight_gets_no_cors_headers() -> None:
    app = fakes.build()
    response = app.client.options(
        "/auth/login",
        headers={"Origin": "https://example.invalid", "Access-Control-Request-Method": "POST"},
    )
    assert not [h for h in response.headers if h.lower().startswith("access-control-")]


# (method, path, roles allowed). Every route of the API except login, /healthz and /metrics.
MATRIX = [
    ("post", "/auth/logout", {"analyst", "admin"}),
    ("get", "/me", {"analyst", "admin"}),
    ("get", "/meta", {"analyst", "admin"}),
    ("get", "/incidents", {"analyst", "admin"}),
    ("get", "/incidents/{id}", {"analyst", "admin"}),
    ("get", "/incidents/{id}/alerts", {"analyst", "admin"}),
    ("post", "/incidents/{id}/decision", {"analyst", "admin"}),
    ("post", "/incidents/{id}/followups", {"analyst", "admin"}),
    ("get", "/incidents/{id}/followups", {"analyst", "admin"}),
    ("post", "/admin/incidents/{id}/requeue", {"admin"}),
    ("get", "/stream", {"analyst", "admin"}),
]


def test_the_matrix_covers_every_route() -> None:
    app = fakes.build()
    paths = app.client.app.openapi()["paths"]  # type: ignore[attr-defined]
    routes = {(m, p.replace("{incident_id}", "{id}")) for p, ops in paths.items() for m in ops}
    open_routes = {("post", "/auth/login"), ("get", "/healthz")}
    assert routes - open_routes == {(m, p) for m, p, _ in MATRIX}


@pytest.mark.parametrize(("method", "path", "roles"), MATRIX)
def test_roles(method: str, path: str, roles: set[str]) -> None:
    url = path.replace("{id}", fakes.INCIDENT)
    body: dict[str, str] | None = {} if method == "post" else None
    anonymous = fakes.build()
    response = anonymous.client.request(method, url, headers=fakes.HEADERS, json=body)
    assert response.status_code == 401
    for role in ("analyst", "admin"):
        if path == "/stream" and role in roles:
            continue  # it never ends; test_stream.py reads it
        app = fakes.build()
        app.login(role)
        status = app.client.request(method, url, headers=fakes.HEADERS, json=body).status_code
        assert (status == 403) == (role not in roles) and status != 401


def test_made_up_names_cannot_grow_the_login_counters_without_limit() -> None:
    app = fakes.build()
    limiter = LoginLimiter(app.redis, buckets=8)

    async def spray() -> list[str]:
        for i in range(300):
            await limiter.attempt(f"nobody-{i}", "10.0.0.1")
        return [key.decode() for key in await app.redis.keys("gw:login:*")]

    keys = asyncio.run(spray())
    assert 0 < len(keys) <= 8


def test_a_login_is_refused_at_once_when_every_hash_slot_is_taken() -> None:
    app = fakes.build()
    app.client.app.state.hashing = HashSlots(0)  # type: ignore[attr-defined]
    response = app.login()
    assert response.status_code == 429 and response.headers["retry-after"] == "1"
    # A busy refusal is not a failed password: the account is not blocked afterwards.
    app.client.app.state.hashing = HashSlots()  # type: ignore[attr-defined]
    assert app.login().status_code == 200


def test_no_more_hashes_run_at_once_than_there_are_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    running, most = 0, 0

    def slow(stored: str, password: str) -> bool:
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.05)
        running -= 1
        return False

    monkeypatch.setattr(users, "_matches", slow)
    store = fakes.FakeStore()

    async def attempts() -> list[object]:
        slots = HashSlots(2)
        return await asyncio.gather(
            *(users.authenticate(store, "analyst", "wrong", slots) for _ in range(6)),
            return_exceptions=True,
        )

    found = asyncio.run(attempts())
    assert most <= 2
    assert sum(isinstance(r, users.Busy) for r in found) == 4


@pytest.mark.parametrize("change", ["disabled", "deleted"])
def test_a_disabled_or_deleted_account_is_refused_on_its_next_request(change: str) -> None:
    app = fakes.build()
    app.login()
    assert app.client.get("/me").status_code == 200
    if change == "disabled":
        app.store.users["analyst"]["disabled"] = True
    else:
        del app.store.users["analyst"]
    assert app.client.get("/me").status_code == 401


def test_a_demoted_account_loses_the_role_on_its_next_request() -> None:
    app = fakes.build()
    app.login("admin")
    assert app.client.get("/me").json()["role"] == "admin"
    app.store.users["admin"]["role"] = "analyst"
    assert app.client.get("/me").json()["role"] == "analyst"


def test_the_placeholder_from_env_example_is_the_one_refused() -> None:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert f"GATEWAY_ADMIN_PASSWORD={PLACEHOLDER}" in example
    assert f"AGENT_QUARANTINE_KEY={PLACEHOLDER}" in example


@pytest.mark.parametrize(
    "name", ["GATEWAY_JWT_SECRET", "GATEWAY_ANALYST_PASSWORD", "GATEWAY_ADMIN_PASSWORD"]
)
def test_the_gateway_does_not_start_with_a_placeholder(name: str) -> None:
    env = {"GATEWAY_JWT_SECRET": fakes.SECRET, name: PLACEHOLDER}
    with pytest.raises(ValueError, match=rf"{name} still holds the placeholder.*make env") as error:
        Config.from_env(env)
    assert PLACEHOLDER not in str(error.value)


def test_gateway_users_are_not_seeded_with_a_placeholder() -> None:
    store = fakes.FakeStore()
    store.users.clear()
    env = {"GATEWAY_ANALYST_PASSWORD": "a-real-one", "GATEWAY_ADMIN_PASSWORD": PLACEHOLDER}
    with pytest.raises(ValueError, match="GATEWAY_ADMIN_PASSWORD still holds"):
        asyncio.run(users.seed(store, env))
    assert store.users == {}


def test_the_investigator_refuses_the_placeholder_quarantine_key() -> None:
    with pytest.raises(ValueError, match="AGENT_QUARANTINE_KEY still holds"):
        InvestigatorConfig.from_env({"AGENT_QUARANTINE_KEY": PLACEHOLDER})
