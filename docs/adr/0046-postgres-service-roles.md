# ADR 0046: A Postgres role for each service

- Status: accepted
- Date: 2026-12-26

## Context

The investigator and the gateway both connected to Postgres as the database owner. The investigator
reads text an attacker can write, and it could have inserted a decision approving its own proposal
or rewritten the audit trail. The gateway faces the browser and could have created users.

## Decision

- **Two login roles**, `investigator_service` and `gateway_service`, created by a migration with
  only the rights their statements use.
  - The investigator reads decisions and **cannot write them**. It can insert audit rows but not
    change or delete them, and cannot read `gateway.users`.
  - The gateway inserts decisions, follow-up questions and requeue requests. It cannot write audit
    rows or create users, and may change only `password_hash` of a user. It may update the `error`
    column of an incident, which `SELECT ... FOR UPDATE` needs.
- **Passwords are not in the migration.** `make env` generates them and `make pg-users` sets them;
  `make demo` checks that both roles can log in.
- **LangGraph's checkpoint tables** are created by `make pg-users` as the owner and given to the
  investigator, which migrates them itself. That is why it may create in `public`.
- **The migrations, `make decide`, the CLI tools and the evaluation harnesses** run on the host as
  the owner. Only the two containers use the new roles.

## Alternatives considered

- **Row-level security**: the rights needed differ by table and column, not by row.
- **One shared service role**: would still let the investigator write its own decisions.
- **Triggers that forbid changes to the audit table**: the owner can drop them, and they say nothing
  about who may insert a decision.
- **Passwords in the migration or in Compose's init scripts**: a secret in git, or a role that
  exists only on a fresh volume.

## Consequences

- A new statement in either service may need a new grant. The migration revokes everything before
  it grants, so the file is the whole list, and an integration test checks what is denied and what
  is allowed.
- Existing installations must run `make pg-migrate pg-users` once, or the two services cannot log
  in.
- The owner's password is still in `.env` for the host tools.
