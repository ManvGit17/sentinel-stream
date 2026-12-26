# ADR 0033: Authentication and roles

- Status: accepted
- Date: 2026-12-24

## Context

Approving an action must be tied to a person, even on a local demo. The browser's `EventSource`
cannot send an `Authorization` header.

## Decision

- **A JWT (HS256) in a cookie** `ss_session`: `HttpOnly`, `SameSite=Strict`, `Path=/`, `Secure` by
  setting (off locally). 30 minutes, renewed when less than 10 remain. Logout puts the token's id
  on a Redis denylist until it would have expired.
- **CSRF**: `SameSite=Strict`, and every `POST` needs `X-Sentinel-Request: 1`. Another site cannot
  send a custom header without a CORS preflight, and the gateway answers no CORS headers.
- **Passwords**: argon2id with the library's defaults, rehashed on login when they change. Unknown
  user, wrong password and disabled account give one answer, after the same work.
- **Login limit**: 5 failures per user and address in 15 minutes, then 429.
- **Two roles.** `analyst` reads, decides and asks follow-ups. `admin` can also requeue. A test
  walks every route with no session, as analyst and as admin.
- **Two local users**, created by `make gateway-users` from passwords `make env` generates.

## Alternatives considered

- **A bearer token in `localStorage`**: readable by any script on the page, and unusable for SSE.
- **A token in the stream's URL**: ends up in logs and history.
- **Server-side sessions**: would work; the denylist already needs Redis, and a JWT keeps the
  usual request to one lookup.
- **A CSRF token**: more moving parts than a required header with no CORS.

## Consequences

- Through the console's proxy every browser arrives from one address, so the limit is in practice
  per user name, and someone can lock a known user name out for 15 minutes.
- Out of scope: HTTPS, single sign-on, user management screens, password change.

## Update 2026-12-25: account state on every request, and a bounded login

- **Disabled and demoted accounts.** Every authenticated request reads the account from
  `gateway.users`, not only the login. A disabled or deleted account gets 401 on its next request, a
  changed role applies at once, and an open event stream ends at its next re-check (about 10 s). It
  costs one primary-key read per request.
- **Login memory.** Each argon2id check takes 64 MiB in a 256 MiB container. At most two run at once;
  a third login is refused with 429 and `Retry-After: 1` instead of waiting with its memory. The
  failure counters are spread over at most 4,096 Redis keys, so made-up user names cannot grow them
  without limit; two names in one bucket share a count, which can only block sooner.
- **Placeholders.** `make gateway-users`, the gateway and the investigator refuse the value
  `.env.example` gives its secrets. `make env` keeps existing lines, so the message says to delete the
  line first.

## Update 2026-12-26: counting before checking, and logout of every copy

- **The attempt is counted before the password is checked.** The limit was read first and the
  failure counted afterwards, so requests sent at once all passed the read. One Redis transaction
  now counts the attempt and answers, and a correct login (or a login refused because both hash
  slots were busy) gives its attempt back.
- **One token id per login.** A renewed cookie had a new id, so logging out with one copy left the
  others valid. Renewal now keeps the id, and the denylist entry lasts a full token lifetime from
  the logout, so every copy of the session is refused.
