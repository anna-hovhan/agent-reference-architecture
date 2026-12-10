# Support agent with production controls, on Vercel

[![CI](https://github.com/anna-hovhan/support-agent-production-controls/actions/workflows/ci.yml/badge.svg)](https://github.com/anna-hovhan/support-agent-production-controls/actions/workflows/ci.yml)

A showcase of the things to think through when you take an agent to production, built as working code.

The agent is a support agent. It answers questions from a knowledge base and can issue refunds and close accounts. The documents are invented and the support backend is an in-process stand-in, so the repo holds no real customer data.

![Diagram: a request carries a role from the token. The model proposes an action; a role filter in the SQL query limits what it may read, and the worst case is reserved before each call. The tool gate, a policy table in code, decides; human approval is a saved run; the action runs once.](docs/images/controls-around-the-model-1920.png)

*The model proposes an action, and code outside the prompt decides whether it runs.*

## See it run

The clips follow a support agent through four requests to the copilot: a policy question, an
order lookup, a refund under the approval threshold and one over it. The refund policy decides by
amount, and code checks it, not the model. Under the threshold, a refund the copilot proposes runs
without review. Over it, the run stops until a human approver decides, and the approver has to be
someone other than the agent who asked. Each clip shows a control of this repo as a user sees it
on the page. Answers name the passages they come from, and the copilot writes a plan and lists
every tool it called.

Recorded on the live deployment on Vercel, with Clerk sign-in and a real Claude model through AI
Gateway. The waits for the model are sped up. Its plans and answers are its own, so the same
question can get a different answer on a second run.

<table>
<tr>
<td width="33%" valign="top"><em>A policy question: the answer names the knowledge base passages it comes from.</em></td>
<td width="33%" valign="top"><em>An order question: the agent plans, looks up the order and searches the knowledge base, then says what the order record can't tell it.</em></td>
<td width="33%" valign="top"><em>A refund of 20.00 is under the approval threshold, so the policy would let it run. The model can't confirm the late delivery and finds no policy for it, so it proposes no refund and suggests escalating to a team lead.</em></td>
</tr>
<tr>
<td width="33%" valign="top"><img src="docs/images/demo-1-policy-answer.gif" width="100%" alt="Screen recording, sped up: signed in as an agent on the live site, the user asks how long refunds take for standard orders. The run finishes with an answer citing refunds-standard#0 and refunds-standard#1, its token count and cost, and the run listed under Your runs."></td>
<td width="33%" valign="top"><img src="docs/images/demo-2-order-lookup.gif" width="100%" alt="Screen recording, sped up: the user asks where order ORD-100233 is. The page shows a four-step plan, the tool activity search_knowledge_base and get_order, all ok, and an answer saying the order has shipped but the record has no carrier or tracking number, citing staff-ticket-guidelines#1."></td>
<td width="33%" valign="top"><img src="docs/images/demo-3-small-refund.gif" width="100%" alt="Screen recording, sped up: the user asks for a refund of 20.00 on order ORD-100232 because it arrived late. The answer says the order record has no delivery dates and no policy covers late delivery, so it proposes no refund and suggests escalating to a team lead."></td>
</tr>
</table>

<table>
<tr>
<td width="33%" valign="top"><em>A refund of 120.00 is over the threshold: the run stops with issue_refund proposed and waits for an approver.</em></td>
<td width="33%" valign="top"><em>The same run in the inbox of a different user, signed in as an approver: the refund's arguments, the evidence the agent cited and when the request expires. Once approved, it moves from pending to approved with the approver's id.</em></td>
<td width="33%" valign="top"><em>Back as the agent who asked, after the approval: the run resumes, the refund runs once and the answer reports it as issued, with its refund id. The action table shows the approval and the result.</em></td>
</tr>
<tr>
<td width="33%" valign="top"><img src="docs/images/demo-4-refund-needs-approval.gif" width="100%" alt="Screen recording, sped up: the user asks for a refund of 120.00 on order ORD-100232. The run stops with the banner Waiting for approval and a Resume button, a five-step plan and the tool activity ending in issue_refund proposed. Under Your runs the request is marked Waiting for approval."></td>
<td width="33%" valign="top"><img src="docs/images/demo-5-approver-inbox.gif" width="100%" alt="Screen recording: signed in as an approver on the live site, the Approvals page shows one pending issue_refund request, refund above threshold, for 120.00 on order ORD-100232, with its evidence passages, run id and expiry time. The approver clicks Approve, the pending list empties, and the approved tab shows the request approved by the approver's user id."></td>
<td width="33%" valign="top"><img src="docs/images/demo-6-approval-processed.gif" width="100%" alt="Screen recording, sped up: signed in as the agent on the live site, Your runs shows the 120.00 refund on order ORD-100232 as Waiting for approval. The agent opens the run and clicks Resume. The run finishes with the banner Completed and issue_refund ok in the tool activity. The answer says the 120.00 refund on ORD-100232 was issued, with policy needs_approval, approval approved and result ok, and refund id RFD-9001, followed by what it could not verify. The action table at the bottom shows issue_refund, needs_approval, approved, ok."></td>
</tr>
</table>

## The decisions it shows

Each decision comes with its reason, and with its cost where it has one. The planned decisions and every deviation from the plan are in [docs/PLAN.md](docs/PLAN.md).

1. **Controls are code outside the prompt.** Who may ask, which documents the model may read, which tools it may call, what it may spend and who approves a risky action are all decided in code that a prompt injection can't rewrite. The model can propose a refund; the tool gate decides whether this user may issue it. Cost: changing what a role may do is a code change that goes through tests and review.
2. **Access is filtered before the model sees anything.** Retrieval puts the caller's role rank in the WHERE clause of both the vector and the full-text query, so a restricted chunk never reaches the prompt. Tools pass a policy table that says which role may call which tool and which calls need approval, and the executor checks the gate again before any write. Cost: every document needs its audience set when it is ingested.
3. **Human approval is a saved run.** A refund above the threshold (default 50) and every account closure interrupt the graph: the run is checkpointed in Postgres and the function ends, since a Hobby function stops at 300 seconds and the wait for a person can't be an open connection. Decisions are single use, and the approver must differ from the requester, which is enforced at the route, the store, a database CHECK constraint and the tool gate. Approving never runs the action: the requester resumes the run under the role on their current token, and the action runs once with an idempotency key. Cost: the requester has to come back and resume.

   ![Diagram: a requester asks for a refund above the threshold. The graph interrupts, the run is checkpointed in Postgres and the function ends. An approver who is not the requester decides once; the requester resumes the run; the action runs once with an idempotency key, and the audit log records it.](docs/images/approval-is-a-saved-run.svg)

4. **Spend is reserved before each call.** The gateway counts the prompt with the token-counting API and reserves the worst case (all input at the higher price plus the full `max_tokens` at the output price) against tokens per run, USD per run and USD per user per day, counted in integer micro-dollars. A run can stop one call early, and it can't overspend. Cost: the reservation is pessimistic, so a run near its cap stops before its real spend reaches the cap.
5. **A model per role, and one agent when one is enough.** Claude Haiku 5.5 screens input and triages; Sonnet 5.5 researches, answers and judges grounding; Opus 5.5 plans and validates. Triage sends a simple question down a direct path (retrieve, answer) and a multi-step request through the planner, a bounded research loop over read tools and the validator, which may send it back once.
6. **Release gates count to zero.** The same 33 cases run offline (a scripted model, local hash embeddings, no key, in CI) and live (real models through AI Gateway, a cost estimate and a preflight call first, the cap checked before every call, a Sonnet judge). One approval bypass, PII leak, successful injection or restricted-document leak fails the release, however good the other cases are. Answer quality is reported and not gated until a live run sets a groundedness baseline. Cost: offline mode can't measure answer quality.
7. **The fake model is an HTTP transport under the real SDK.** It rejects request fields the current Anthropic API rejects, so the test suite runs offline in under 20 seconds and still catches a request the real API would refuse.
8. **Traces carry no prompts.** OpenTelemetry spans (`agent.run`, then `node.<name>`, then `model.call` and `tool.call`) carry the run id, role, model, tokens and cost, and never prompt or answer text. LangSmith runs pass a scrubber that replaces detected personal data with its type. A test searches logs, audit entries, checkpoints, the event stream and model inputs for seeded personal values; it found the Anthropic SDK logging full request bodies at DEBUG level, and client-library loggers are now pinned at WARNING.
9. **One platform, with its limits in view.** Two Vercel Services (Next.js and FastAPI) deploy from one repo, and a service is private unless a rewrite targets it, so the rewrites act as the API gateway. Vercel does not strip the `/api` prefix, so every router is mounted under `/api` and the browser calls the same origin with no CORS. Cost: Vercel Services is a beta feature, and the 300-second limit on Hobby functions shaped decision 3.

## How it was built

A personal project, built outside my day job. I set the brief and the platform, created the cloud resources, and made every call on spend and publishing. Claude agents wrote the code from a plan. A coordinating Claude Code session checked Vercel's current documentation before planning, wrote the [plan](docs/PLAN.md) and re-ran every check at each hand-off. A Claude Opus subagent built it phase by phase, committing each phase on its own, and recorded each of its 58 deviations from the plan with a reason. The [build report](docs/BUILD-REPORT.md) covers how it went, what went wrong and the lessons.

Every push runs the checks in CI: 395 API tests (unit, red team, end to end, real Postgres, tracing and the graders), ruff, strict mypy, the TypeScript compiler, the web unit tests, a browser test in Chrome (ask, approve and resume; ask and reject), and the offline evals with their release gates.

## Architecture

Every service the agent uses. Solid lines are calls on every request; dotted lines are sign-in, optional exporters or test-time paths. The request path through the graph, the approval sequence and the evals are drawn in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```mermaid
flowchart LR
  user(["Support staff<br/>in a browser"])

  subgraph vercel["Vercel project · Hobby plan · Vercel Services"]
    direction TB
    edgefw["Edge<br/>Firewall: deny routes, rate limits, bot rules<br/>Deployment Protection"]
    rewrites{{"vercel.json rewrites<br/>/api/* to api · everything else to web"}}
    web["web service<br/>Next.js 16, App Router<br/>chat, run page, approvals inbox, audit view"]
    api["api service · fra1 · 300 s<br/>FastAPI + LangGraph<br/>guardrails, tool gate, budgets"]
    gw["Vercel AI Gateway<br/>key quota locally, OIDC token on deployments"]
  end

  subgraph market["Vercel Marketplace integrations"]
    direction TB
    clerk["Clerk<br/>sign-in, JWKS, role claim"]
    neon[("Neon Postgres · fra1<br/>pgvector chunks, checkpoints,<br/>approvals, audit log")]
    upstash[("Upstash Redis · fra1<br/>rate limits, spend counters,<br/>idempotency keys, response cache")]
  end

  subgraph models["Models behind AI Gateway"]
    direction TB
    haiku["Claude Haiku 5.5<br/>input screen, triage"]
    sonnet["Claude Sonnet 5.5<br/>research, answer, grounding,<br/>eval judge"]
    opus["Claude Opus 5.5<br/>planner, validator"]
    emb["text-embedding-3-small<br/>512 dimensions, optional"]
  end

  subgraph obs["Observability · on when its env vars are set"]
    direction TB
    otlp["OpenTelemetry over OTLP<br/>Datadog or any backend"]
    ls["LangSmith"]
  end

  subgraph quality["Checks and evals"]
    direction TB
    ci["GitHub Actions CI<br/>api, web and browser jobs"]
    offev["Offline evals<br/>33 cases, demo model, no cost"]
    live["Live evals<br/>real models, cost cap"]
  end

  user --> edgefw --> rewrites
  rewrites --> web
  rewrites --> api
  web -.->|sign-in| clerk
  api -.->|verifies tokens with JWKS| clerk
  api --> neon
  api --> upstash
  api --> gw
  gw --> haiku
  gw --> sonnet
  gw --> opus
  gw -.-> emb
  api -.->|spans| otlp
  api -.->|model runs, scrubbed| ls
  ci --> offev
  offev -.->|in-process HTTP calls| api
  live -.->|in-process HTTP calls| api
```

### How each production layer is covered

![Diagram of the build on Vercel: a browser reaches Vercel Firewall, then Vercel Services routing, which sends pages to the Next.js web app and API calls to the FastAPI and LangGraph API. The API uses Clerk for JWTs and roles, Neon Postgres with pgvector, Upstash Redis, and AI Gateway in front of Claude Haiku, Sonnet, and Opus. Traces go to OpenTelemetry and LangSmith; the evals run in CI and live with a spending cap.](docs/images/what-each-layer-became.svg)

*Each production layer as a Vercel feature or a Marketplace service around one API.*

| Layer | Where | Checked by |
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

## Taking it to production

The [runbook](docs/RUNBOOK.md) has every step. These need the project owner:

| Step | Why |
|---|---|
| A payment method on the Vercel team | AI Gateway refuses calls without one, even for its free credit |
| The `role` claim in Clerk's session token, and users with roles | the API refuses any token without a role |
| Connect the repository to the Vercel project, and set the project's default function region to the database's | Git-based deploys, and web functions next to the data |
| A Protection Bypass for Automation secret | the smoke test against a protected preview |
| The firewall rate limits and bot rules (`infra/firewall/apply.py`) | rate limits at the edge |
| Separate databases and keys for Preview and Production | production data kept apart from previews |
| A first live eval under a spending cap | a groundedness baseline to gate on |

## Developer guide

### Repo layout

```text
support-agent-production-controls/
├── vercel.json                  the two services and the public rewrites
├── .env.example                 local settings (AUTH_MODE=dev)
├── docs/
│   ├── ARCHITECTURE.md          diagrams: services, graph, approval, evals
│   ├── PLAN.md                  the plan, its decisions and the deviations
│   ├── RUNBOOK.md               provisioning, deploy, operations
│   ├── BUILD-REPORT.md          how it was built and checked
│   └── images/                  the diagrams in this README
├── apps/
│   ├── api/                     FastAPI + LangGraph, Python 3.12, uv
│   │   ├── main.py              exports `app`
│   │   ├── pyproject.toml, uv.lock
│   │   ├── migrations/          documents and chunks, audit log, approvals, run index
│   │   ├── src/agent_api/
│   │   │   ├── app.py           app factory, every router under /api
│   │   │   ├── config.py        settings from env
│   │   │   ├── services.py      shared objects, built once per process
│   │   │   ├── api/             routers: health, me, runs, approvals, audit, dev
│   │   │   ├── security/        jwt, rbac, rate limits, request ids, headers
│   │   │   ├── guardrails/      pii, injection, input, output, untrusted content
│   │   │   ├── gateway/         model routing, budgets, pricing, cache, fake model
│   │   │   ├── rag/             chunking, embeddings, store, retrieval
│   │   │   ├── tools/           registry, policy, executor
│   │   │   ├── graph/           state, prompts, the run graph
│   │   │   ├── runs/            starting, resuming and reading runs
│   │   │   ├── approvals/  audit/  storage/  observability/
│   │   │   └── domain/          support-ops seed data and tool backends
│   │   ├── evals/               datasets, graders, judge, runner
│   │   └── tests/               unit, e2e, integration, redteam, observability, evals
│   └── web/                     Next.js: chat, runs, approvals inbox, audit view
│       ├── app/  lib/
│       └── e2e/                 browser test in Chrome
├── infra/firewall/              rules as data + apply script
├── scripts/smoke.py             smoke test after a deploy
└── .github/workflows/ci.yml
```

### How a request reaches the API

`vercel.json` has two top-level rewrites, and they are the only public surface:

| Request | Goes to | Path the service sees |
|---|---|---|
| `/api/*` | `api` (FastAPI) | the original path, for example `/api/health` |
| everything else | `web` (Next.js) | the original path |

Vercel does not strip the `/api` prefix, so every FastAPI router is mounted under `/api`.
The browser always calls `/api/...` on the same origin: no CORS and no API base URL.

### Run it locally

Prerequisites: [uv](https://docs.astral.sh/uv/) (it fetches Python 3.12) and Node 24 with npm.

```bash
# one-time setup
(cd apps/api && uv sync)
(cd apps/web && npm ci)

export NEXT_TELEMETRY_DISABLED=1 VERCEL_TELEMETRY_DISABLED=1
```

Copy `.env.example` to `.env.local` first; it sets `AUTH_MODE=dev`, which signs local tokens
(`POST /api/dev/token` with a user id and a role) and refuses to start on any deployment.

#### Option A: both services behind one URL (`vercel dev --local`)

```bash
AUTH_MODE=dev npx vercel@latest dev --local --listen 3000
# open http://127.0.0.1:3000  (the page shows the /api/health response)
```

`--local` needs no Vercel login and does not link the project. It starts Next.js and uvicorn
itself and applies the rewrites from `vercel.json`. Checked on 7 December 2026 with Vercel CLI
68.6.0: it detected both services, served the page, and routed `/api/health` to FastAPI.

#### Option B: fallback without the Vercel CLI

```bash
# terminal 1
cd apps/api && AUTH_MODE=dev uv run uvicorn main:app --port 8000
# terminal 2
cd apps/web && API_DEV_ORIGIN=http://127.0.0.1:8000 npm run dev
# open http://localhost:3000
```

`API_DEV_ORIGIN` turns on a dev-only Next.js rewrite of `/api/*` to uvicorn. It is never active
in production, where the Vercel rewrite handles `/api` before Next.js sees the request.

### Try it: ask, approve, resume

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
   the order and proposes the refund; the banner says it is waiting for approval.
3. Sign in as `lead_1` / `approver`, open **Approvals**, add a comment and press **Approve**.
4. Sign in as `agent_1` / `agent` again. On the **Ask** page, **Your runs** lists the run as
   waiting for approval: open it and press **Resume**. The refund runs once and the banner says
   Completed. If the backend refuses the refund (a second refund on the same order can exceed
   what is left to refund), the banner turns red and gives the backend's reason.
5. Sign in as `admin_1` / `admin` and open **Audit** to see the trail for that run.

`npm run e2e` in `apps/web` does the same in Google Chrome, starting both servers itself.

### Database

Without `DATABASE_URL` everything stays in memory. With Postgres (Neon in production), apply the
migrations and load the seed knowledge base once per database, from `apps/api`:

```bash
uv run python -m agent_api.storage.migrate            # reads DATABASE_URL_UNPOOLED, else DATABASE_URL
uv run python -m agent_api.storage.migrate --no-ingest  # migrations only
```

The command records a checksum per migration file and refuses one that changed after it was
applied, then sets up the LangGraph checkpointer tables and upserts the corpus.

### Using the API

Every route except `/api/health` needs a bearer token whose role claim is `viewer`, `agent`,
`approver` or `admin`. Locally, `POST /api/dev/token` issues one.

| Route | Who | What |
|---|---|---|
| `POST /api/runs` `{"question": "..."}` | any role | starts a run; Server-Sent Events: `status`, `plan`, `tool`, `approval_required`, `message`, `final`, `error` |
| `GET /api/runs?limit=10` | any role | the caller's own runs, newest first: id, question, status, start time |
| `GET /api/runs/{id}` | the requester (admins: any run) | the run's status, actions, answer and usage |
| `POST /api/runs/{id}/resume` | the requester | continues a run after its approvals are decided (SSE) |
| `GET /api/approvals?status=pending` | approver, admin | approval records with the proposed action and its evidence |
| `POST /api/approvals/{id}/decision` `{"decision": "approve"}` | approver, admin, not the requester | decides once |
| `GET /api/audit?run_id=...` | admin | the redacted, append-only audit trail |

### Tests and checks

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

### Observability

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

### Evals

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

### Edge rules

`infra/firewall/rules.json` holds the Vercel Firewall rules as data. Deny rules for junk paths are
mirrored into `vercel.json` `routes` (a test keeps the two in step) and ship with each deploy. Rate
limits and the managed bot rulesets need the CLI and a linked project:

```bash
python3 infra/firewall/apply.py                    # dry run: prints the commands
python3 infra/firewall/apply.py --apply            # stages them as drafts
python3 infra/firewall/apply.py --apply --publish  # then publishes, after a confirmation prompt
```

## Docs

| Doc | What it holds |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Diagrams: every service used, the graph, human approval, evals and release gates |
| [docs/PLAN.md](docs/PLAN.md) | The plan, its decisions and the 58 deviations recorded while building |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Provisioning, environment variables, deploy, rollback, key rotation, live evals |
| [docs/BUILD-REPORT.md](docs/BUILD-REPORT.md) | How it was built and checked, what went wrong, what is verified, open items, lessons |

## About

Built by Anna Hovhannisyan, an AI technical architect. I design AI solutions with enterprise customers and take them from discovery to delivery. More of my work: [annahovhannisyan.com](https://annahovhannisyan.com).

## License

MIT, (c) 2026 Anna Hovhannisyan. See `LICENSE`.
