# Agent Control Plane console

A read-and-approve dashboard for one tenant. It reads the `/v1` API on the server, so the API
key is never shipped to the browser.

Pages:

- **Overview**: spend, approval queue, recent runs, 7-day gateway cost.
- **Runs**: cursor-paginated run list; a run timeline with each step's action, arguments and
  result.
- **Approvals**: pending actions with the exact `args_digest`; approve or reject with a note.
- **Usage & cost**: 14-day cost series, cache efficiency, tokens and tenant budget.

## Run locally

```bash
cd apps/console
npm install
ACP_API_URL=http://localhost:8000 \
ACP_API_KEY=acp_... \
npm run dev
```

Open <http://localhost:3001>. The key must belong to the tenant you want to see. `approver` or
`admin` is required to decide actions; `viewer` can read every page.

With Docker Compose:

```bash
ACP_CONSOLE_API_KEY=acp_... make console
```

`make console` builds the image and starts it on `:3001`; it talks to the API at
`http://api:8000` inside the compose network.

## Checks

```bash
npm run lint
npm run typecheck
npm test
npm run build
```

The component and chart tests use Vitest + jsdom. Page rendering is exercised by `next build`;
the pages are `force-dynamic` so no API is needed at build time.
