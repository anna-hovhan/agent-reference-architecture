# Support Ops Copilot: a reference-architecture agent on Vercel

An agent that follows an enterprise reference architecture (edge security, auth and roles,
input and output guardrails, FastAPI + LangGraph orchestration, human approval for sensitive
actions, RAG and tools with access control, cost controls, observability). It deploys as one
Vercel project with two [Vercel Services](https://vercel.com/docs/services):

- `web`: Next.js (App Router, TypeScript, Tailwind) in `apps/web`
- `api`: FastAPI + LangGraph on Python 3.12 in `apps/api`

All data is invented seed data. The plan, decisions and progress are in [docs/PLAN.md](docs/PLAN.md).

## How a request reaches the API

`vercel.json` has two top-level rewrites, and they are the only public surface:

| Request | Goes to | Path the service sees |
|---|---|---|
| `/api/*` | `api` (FastAPI) | the original path, for example `/api/health` |
| everything else | `web` (Next.js) | the original path |

Vercel does not strip the `/api` prefix, so every FastAPI router is mounted under `/api`.
The browser always calls `/api/...` on the same origin: no CORS and no API base URL.

## Run it locally

Prerequisites: [uv](https://docs.astral.sh/uv/) (it fetches Python 3.12) and Node 24 with npm.

```bash
# one-time setup
(cd apps/api && uv sync)
(cd apps/web && npm ci)

export NEXT_TELEMETRY_DISABLED=1 VERCEL_TELEMETRY_DISABLED=1
```

Copy `.env.example` to `.env.local` first; it sets `AUTH_MODE=dev`, which signs local tokens
(`POST /api/dev/token` with a user id and a role) and refuses to start on any deployment.

### Option A: both services behind one URL (`vercel dev --local`)

```bash
AUTH_MODE=dev npx vercel@latest dev --local --listen 3000
# open http://127.0.0.1:3000  (the page shows the /api/health response)
```

`--local` needs no Vercel login and does not link the project. It starts Next.js and uvicorn
itself and applies the rewrites from `vercel.json`. Checked on 7 December 2026 with Vercel CLI
68.6.0: it detected both services, served the page, and routed `/api/health` to FastAPI.

### Option B: fallback without the Vercel CLI

```bash
# terminal 1
cd apps/api && AUTH_MODE=dev uv run uvicorn main:app --port 8000
# terminal 2
cd apps/web && API_DEV_ORIGIN=http://127.0.0.1:8000 npm run dev
# open http://localhost:3000
```

`API_DEV_ORIGIN` turns on a dev-only Next.js rewrite of `/api/*` to uvicorn. It is never active
in production, where the Vercel rewrite handles `/api` before Next.js sees the request.

## Try it: ask, approve, resume

With the API in dev mode and `MODEL_TRANSPORT=fake`, a built-in demo model answers, so no key is
needed and nothing is billed:

```bash
# terminal 1
cd apps/api && AUTH_MODE=dev MODEL_TRANSPORT=fake uv run uvicorn main:app --port 8000
# terminal 2
cd apps/web && API_DEV_ORIGIN=http://127.0.0.1:8000 NEXT_PUBLIC_AUTH_MODE=dev npm run dev
# open http://localhost:3000
```

1. In the header, enter user id `agent_1`, role `agent`, and press **Use**.
2. Ask `Refund 120.00 on order ORD-100232, it arrived late.` The run plans, searches, looks up
   the order and proposes the refund; the banner says it is waiting for approval. Note the run id.
3. Sign in as `lead_1` / `approver`, open **Approvals**, add a comment and press **Approve**.
4. Sign in as `agent_1` / `agent` again, open the run (`/runs/<run id>`) and press **Resume**.
   The refund runs once and the banner says Completed.
5. Sign in as `admin_1` / `admin` and open **Audit** to see the trail for that run.

`npm run e2e` in `apps/web` does the same in Google Chrome, starting both servers itself.

## Database

Without `DATABASE_URL` everything stays in memory. With Postgres (Neon in production), apply the
migrations and load the seed knowledge base once per database, from `apps/api`:

```bash
uv run python -m agent_api.storage.migrate            # reads DATABASE_URL_UNPOOLED, else DATABASE_URL
uv run python -m agent_api.storage.migrate --no-ingest  # migrations only
```

The command records a checksum per migration file and refuses one that changed after it was
applied, then sets up the LangGraph checkpointer tables and upserts the corpus.

## Using the API

Every route except `/api/health` needs a bearer token whose role claim is `viewer`, `agent`,
`approver` or `admin`. Locally, `POST /api/dev/token` issues one.

| Route | Who | What |
|---|---|---|
| `POST /api/runs` `{"question": "..."}` | any role | starts a run; Server-Sent Events: `status`, `plan`, `tool`, `approval_required`, `message`, `final`, `error` |
| `GET /api/runs/{id}` | the requester (admins: any run) | the run's status, actions, answer and usage |
| `POST /api/runs/{id}/resume` | the requester | continues a run after its approvals are decided (SSE) |
| `GET /api/approvals?status=pending` | approver, admin | approval records with the proposed action and its evidence |
| `POST /api/approvals/{id}/decision` `{"decision": "approve"}` | approver, admin, not the requester | decides once |
| `GET /api/audit?run_id=...` | admin | the redacted, append-only audit trail |

## Tests and checks

```bash
# API
cd apps/api
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest          # unit, end-to-end (scripted fake model) and Postgres tests

# Web
cd apps/web
npm run lint && npm run typecheck && npm test && npm run build
```

No test calls a real model, database service or login. The Postgres tests use an embedded
Postgres 16 with pgvector (`pgserver`, a dev dependency), or `TEST_DATABASE_URL` if it is set;
they skip when neither is available. CI (`.github/workflows/ci.yml`) runs the same commands for
both apps.

## Edge rules

`infra/firewall/rules.json` holds the Vercel Firewall rules as data. Deny rules for junk paths are
mirrored into `vercel.json` `routes` (a test keeps the two in step) and ship with each deploy. Rate
limits and the managed bot rulesets need the CLI and a linked project:

```bash
python3 infra/firewall/apply.py                    # dry run: prints the commands
python3 infra/firewall/apply.py --apply            # stages them as drafts
python3 infra/firewall/apply.py --apply --publish  # then publishes, after a confirmation prompt
```
