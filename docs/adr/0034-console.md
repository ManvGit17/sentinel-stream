# ADR 0034: Console

- Status: accepted
- Date: 2026-12-24

## Context

A thin analyst view over the gateway. Reports, citations and answers can carry text that an
attacker wrote into a log line.

## Decision

- **Next.js (App Router, standalone)** on 127.0.0.1:3100. The browser talks only to it; `/api/*`
  is rewritten to the gateway, so the cookie is same-origin. The rewrite's target is fixed when
  the image is built. Response compression is off so that the event stream is not held back.
- **No state library**: React state and one stream hook per page.
- **Safe rendering**: `react-markdown` without raw HTML, no images, only `http`/`https` links,
  opened with `noopener noreferrer`; no `dangerouslySetInnerHTML` (a lint rule).
- **Headers**: a CSP of `default-src 'self'` with `frame-ancestors 'none'`, plus `nosniff` and a
  referrer policy. `script-src` and `style-src` allow `'unsafe-inline'`, which Next needs without
  a nonce setup; `'unsafe-eval'` only under `next dev`.
- **TypeScript 6.0.3**, not 7: `eslint-config-next` 16.5.3 accepts `typescript < 6.1`.
- **Charts** with Recharts: fixed colour per alert label, a legend, a table view, light and dark.

## Alternatives considered

- **CORS between two origins**: opens the API to preflights and complicates the cookie.
- **A nonce-based CSP**: needs middleware and dynamic rendering of every page.

## Consequences

- `'unsafe-inline'` means the CSP does not stop an injected inline script; the protection is that
  nothing renders attacker text as HTML.
- ESLint 10 is outside the declared range of three plugins inside `eslint-config-next`; lint runs,
  and an upgrade must be checked.

## Update 2026-12-26: rewrites and the script policy

- The `/api/*` rewrite became one rewrite per gateway route (ADR 0032).
- The CSP keeps `'unsafe-inline'`. Removing it needs a nonce, which needs middleware and dynamic
  rendering of every page, and nothing in the console renders attacker text as HTML.
