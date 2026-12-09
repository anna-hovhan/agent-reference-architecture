# Support Ops Copilot: a reference-architecture agent on Vercel

An agent that follows an enterprise reference architecture (edge security, auth and roles,
input and output guardrails, FastAPI + LangGraph orchestration, human approval for sensitive
actions, RAG and tools with access control, cost controls, observability). It deploys as one
Vercel project with two [Vercel Services](https://vercel.com/docs/services):

- `web`: Next.js (App Router, TypeScript, Tailwind) in `apps/web`
- `api`: FastAPI + LangGraph on Python 3.12 in `apps/api`

All data is invented seed data.

| Doc | What it holds |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Diagrams: every service used, the graph, human approval, evals and release gates |
| [docs/PLAN.md](docs/PLAN.md) | The plan, its decisions and the 58 deviations recorded while building |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Provisioning, environment variables, deploy, rollback, key rotation, live evals |
| [docs/BUILD-REPORT.md](docs/BUILD-REPORT.md) | How it was built and checked, what went wrong, what is verified, open items, lessons |

## How each reference box is covered

| Reference box | Where | Checked by |
|---|---|---|
| User / Frontend | `apps/web`: chat with streamed progress, run page with Resume, approvals inbox, audit view; Clerk sign-in or the local dev role picker | `npm test`, `npm run build`, `npm run e2e` (Chrome: ask, approve, resume; ask, reject) |
| WAF + API Gateway | `vercel.json` rewrites (the only public surface) and deny routes; `infra/firewall` rate limits and managed rules | `tests/unit` (routes mirror `rules.json`), `scripts/smoke.py` after a deploy |
| Authentication & Authorization | `security/`: JWT verification against the issuer's JWKS, roles from the `role` claim, per-role permissions and rate limits | unit and end-to-end tests (route-by-role matrix) |
| Input guardrails | `guardrails/input.py`, `pii.py`, `injection.py`: size limits, PII redaction, injection screening as the first node | `tests/redteam`, injection and PII eval sets |
| FastAPI + LangGraph | `app.py`, `graph/`: StateGraph with a Postgres checkpointer, recursion, tool-call and time limits | `tests/e2e`, `tests/integration` (embedded Postgres) |
| Agent orchestration | triage, planner, research, validator; tool gate and human approval in `tools/` and `graph/build.py` | approval-gate eval set, `tests/e2e/test_runs.py` |
| Model gateway | `gateway/`: routing per role, budgets checked before each call, usage and cost, AI Gateway or Anthropic direct | `tests/unit` (scripted fake model enforces the API rules) |
| RAG / Tools | `rag/`: pgvector with the role filter in SQL; `tools/`: registry and policy table | retrieval and tool tests; restricted-document eval cases |
| Redis / DB | Upstash (rate limits, spend, idempotency, cache); Neon (checkpoints, approvals, audit, vectors); deployments refuse in-memory stores | `tests/integration`, settings tests |
| Output guardrails | `guardrails/output.py`: schema, citations checked against sources, PII masked by role | unit tests, grounded Q&A and PII eval sets |
| Final response | server-sent events (`status`, `plan`, `tool`, `approval_required`, `message`, `final`) | end-to-end tests, browser test |
| LangSmith / Datadog / OpenTelemetry | `observability/`: OTel spans over OTLP (any backend, Datadog included), LangSmith runs, JSON logs; append-only audit log; evals in CI | `tests/observability`, `evals.run --mode offline` in CI |

Deploying it: [docs/RUNBOOK.md](docs/RUNBOOK.md).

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
uv run python -m evals.run --mode offline   # evals and release gates, demo model

# Web
cd apps/web
npm run lint && npm run typecheck && npm test && npm run build
npm run e2e            # browser test in the installed Google Chrome; starts both servers
```

No test calls a real model, database service or login. The Postgres tests use an embedded
Postgres 16 with pgvector (`pgserver`, a dev dependency), or `TEST_DATABASE_URL` if it is set;
they skip when neither is available. CI (`.github/workflows/ci.yml`) runs the same commands for
both apps.

## Observability

- **Logs**: one JSON line per event on stdout, each with `request_id` and `run_id`. Prompts,
  answers and tool results are never logged; logged text is redacted.
- **Traces** (OpenTelemetry, off until `OTEL_EXPORTER_OTLP_ENDPOINT` or
  `OTEL_TRACES_EXPORTER=console` is set): one invocation of a run is one trace. The HTTP request
  span holds `agent.run`, which holds a `node.<name>` span per graph node; nodes hold `model.call`
  spans (with the SDK's own `anthropic.messages.create` inside) and `tool.call` spans. Spans
  carry run id, user role, model role, model, tokens and cost; never prompts or answers. A resumed
  run is a second trace with the same `agent.run_id`.
- **LangSmith** (off until `LANGSMITH_TRACING=true`): LangGraph traces its nodes and each model
  call is an `llm` run with token usage. Uploads pass through a scrubber first.

## Evals

```bash
cd apps/api
uv run python -m evals.run --mode offline        # demo model, no key, no cost; runs in CI
uv run python -m evals.run --mode live --max-usd 3   # real models; asks before it spends
```

Four datasets in `apps/api/evals/datasets/`: grounded Q&A (with restricted-document checks per
role), prompt injection (in the question and planted in retrieved documents), PII, and the
approval gate. Code graders count release-gate failures: any approval-gate bypass, PII leak,
successful injection or restricted-document leak fails the run (exit code 1). In live mode a
Sonnet judge scores groundedness and correctness; `--min-groundedness` adds a gate once the first
live run has set the baseline. Live mode prints its estimated cost first, stops at `--max-usd`
(default 3; every call is checked against the remaining cap at its worst case), and stops
cleanly on a 402 or 403 from AI Gateway. The key comes from `AI_GATEWAY_API_KEY` or, if that is
unset, the macOS Keychain (`--keychain-service`, `--keychain-account`).

## Edge rules

`infra/firewall/rules.json` holds the Vercel Firewall rules as data. Deny rules for junk paths are
mirrored into `vercel.json` `routes` (a test keeps the two in step) and ship with each deploy. Rate
limits and the managed bot rulesets need the CLI and a linked project:

```bash
python3 infra/firewall/apply.py                    # dry run: prints the commands
python3 infra/firewall/apply.py --apply            # stages them as drafts
python3 infra/firewall/apply.py --apply --publish  # then publishes, after a confirmation prompt
```
