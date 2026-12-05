# ADR 0012: The console is server-rendered with one server-side tenant key

## Status
Accepted

## Context
The console is the first browser-facing component. Browsers are a hostile place for credentials:
anything in a bundle, a local-storage entry or a `NEXT_PUBLIC_*` variable is readable by the
user and by any script that runs on the page. The console also has no user directory, no login
and no notion of its own identity, while every `/v1` read is already tenant-scoped by a bearer
credential.

Two designs were possible:

1. **Browser talks to the API directly**, holding an API key or an operator's OIDC token in the
   page. This needs a login flow and a way to stop a viewer from keeping an admin token.
2. **The Next.js server talks to the API**, holding one key in its process environment. The
   browser sends no credential and receives only rendered HTML.

## Decision
**The console is a server-rendered app with one server-side tenant key.** Server components and
server actions call `/v1` with `ACP_API_KEY` and `ACP_API_URL`; neither value is exposed to the
browser, and no API call is made from client JavaScript. A deployment therefore displays exactly
one tenant — the one its key belongs to — and the key's role (viewer, approver, admin) bounds
what the console can do. Approve/reject is a server action that posts the digest the server
rendered; the browser never supplies a digest of its own.

The pages are `force-dynamic`, so a build needs no API, key or database. The console adds no
business rules: it reads existing endpoints and calls the existing decision endpoint.

## Consequences
- A stolen browser session cannot yield an API key. Exposing the console to untrusted users still
  requires the operator's own access control in front of it, because the console itself has no
  login and shows everything its key can read.
- A multi-tenant console needs a real login flow and per-user credentials. That is a different
  product decision, not a configuration flag; this ADR deliberately does not fake it.
- The browser cannot bypass role checks: a viewer key produces a `403` for a decision and the
  console surfaces it. Conversely, an `admin` key makes every console visitor effectively an
  admin, so use the least-privileged key that fits the deployment.
- The console can be deployed as a standalone image or as an opt-in compose service without
  changing the API surface, and its tests run without a browser, a database or a worker.
