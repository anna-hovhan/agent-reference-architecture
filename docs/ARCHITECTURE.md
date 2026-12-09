# Architecture

What runs where, which outside services the agent uses, how one request moves through the graph, how human approval works, and how the evals decide whether a build may ship. The plan and its 58 recorded deviations are in [PLAN.md](PLAN.md); how to provision and deploy is in [RUNBOOK.md](RUNBOOK.md); how the build went is in [BUILD-REPORT.md](BUILD-REPORT.md).

## 1. Services map

Everything the agent uses, in one picture. Solid lines are calls on every request; dotted lines are sign-in, optional exporters, or test-time paths.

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

| Service | What it does here | How the app finds it | Plan |
|---|---|---|---|
| Vercel Services | Deploys `web` and `api` from one repo; a service is private unless a top-level rewrite targets it | `vercel.json` | Hobby (beta feature, all plans) |
| Vercel Firewall | Deny rules for junk paths (in `vercel.json`); per-IP rate limits and managed bot rules (applied with `infra/firewall/apply.py`) | `infra/firewall/rules.json` | included |
| Deployment Protection | Preview and production `*.vercel.app` URLs need a Vercel sign-in | project setting | included |
| Vercel AI Gateway | One endpoint for the Anthropic Messages API and embeddings; spend quota per key | `AI_GATEWAY_API_KEY` locally, `VERCEL_OIDC_TOKEN` on deployments | pay as you go, needs a card on file |
| Claude Haiku 5.5, Sonnet 5.5, Opus 5.5 | Model per graph role, set in `gateway/models.py` (ids differ per transport: `anthropic/claude-opus-5.5` on the gateway, `claude-opus-5-5` direct) | routing table | per token |
| Neon Postgres + pgvector | Knowledge-base chunks with the role filter in SQL; LangGraph checkpoints; approvals; append-only audit log | `DATABASE_URL` (requests), `DATABASE_URL_UNPOOLED` (migrations) | Free |
| Upstash Redis | Rate limits, daily spend counters, idempotency keys, response cache; deployments refuse to start without it | `KV_REST_API_URL`, `KV_REST_API_TOKEN` | Free |
| Clerk | Sign-in for the web app; the API verifies its JWTs and reads the role from the `role` claim | `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY` | development instance |
| OpenTelemetry | Spans `agent.run` → `node.<name>` → `model.call` / `tool.call`, metadata only, no prompts | `OTEL_EXPORTER_OTLP_ENDPOINT` | your backend |
| LangSmith | One `llm` run per model call, scrubbed before upload | `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY` | your account |
| GitHub Actions | Lint, types, tests, offline evals, build, browser test on every push and pull request | `.github/workflows/ci.yml` | free for public repos |

## 2. How one request moves through the graph

`POST /api/runs` starts a LangGraph run and streams server-sent events. Simple questions take the direct path; multi-step requests go through the planner. Any node ends the run early, with a recorded reason, when a limit trips.

```mermaid
flowchart TD
  req(["POST /api/runs<br/>JWT checked, role from token,<br/>per-user rate limit"]) --> ig
  ig["input_guard<br/>size limits, PII redaction,<br/>injection screen · Haiku"]
  ig -->|blocked or cache hit| fin
  ig --> tr["triage · Haiku"]
  tr -->|direct| ret["retrieve<br/>hybrid search, role filter in SQL"]
  ret --> ans["answer · Sonnet"]
  tr -->|multi-step| pl["planner · Opus<br/>structured plan"]
  pl --> rs["research · Sonnet<br/>bounded loop over read tools"]
  ans --> az
  rs --> az["authorize_actions<br/>policy table, in code"]
  az --> ap{{"approval<br/>interrupt only, no side effects"}}
  ap --> ex["execute_actions<br/>approved writes only, idempotency keys"]
  ex -->|direct path, no actions| og
  ex --> va["validator · Opus"]
  va -->|revise, at most once,<br/>read tools only| rs
  va --> og["output_guard<br/>schema, citations, grounding judge · Sonnet,<br/>PII masked by role"]
  og --> fin(["finalize<br/>audit entry, final SSE event"])
  lim[["any node: budget, deadline,<br/>tool-call or recursion limit"]] -.-> fin
```

| Node | Model | Effort | `max_tokens` |
|---|---|---|---|
| input screen | Haiku 5.5 | low | 2,000 |
| triage | Haiku 5.5 | low | 2,000 |
| planner | Opus 5.5 | medium | 16,000 |
| research and answer | Sonnet 5.5 | medium | 16,000 |
| validator | Opus 5.5 | medium | 8,000 |
| grounding judge | Sonnet 5.5 | low | 8,000 |

Before every call the gateway counts the prompt with the token-counting API and reserves the worst case (all input at the higher price plus the full `max_tokens` at the output price) against three limits: tokens per run, USD per run, USD per user per day. A run can stop one call early; it cannot overspend.

## 3. Human approval

A refund above the threshold (default 50) and every account closure wait for a person. The run is saved in Postgres and the function ends; nothing holds a connection open while a human decides.

```mermaid
sequenceDiagram
  autonumber
  actor R as Requester (role agent)
  participant W as web
  participant A as api
  participant G as LangGraph run
  participant D as Neon
  actor P as Approver (role approver)
  R->>W: Asks for a refund of 120.00
  W->>A: POST /api/runs (SSE)
  A->>G: start run
  G->>D: checkpoint, approval request, audit entry
  G-->>W: approval_required event, then the function ends
  P->>A: GET /api/approvals
  P->>A: POST /api/approvals/{id}/decision
  A->>D: single-use decision, approver must differ from requester
  R->>A: POST /api/runs/{id}/resume
  A->>G: resume from the checkpoint
  G->>G: approval node re-runs, then execute_actions with an idempotency key
  G->>D: audit entries
  G-->>W: message and final events
```

Self-approval is refused in four places: the decision route, the approvals store, a database `CHECK` constraint and the tool gate. Only the requester can resume, under the role on their current token, so the decision endpoint never runs the action itself.

## 4. Evals and release gates

The same 33 cases run in two modes. Offline mode uses a scripted demo model and local hash embeddings, so it is free and runs in CI. Live mode uses the real models through AI Gateway and adds a model judge.

```mermaid
flowchart LR
  subgraph sets["Datasets · 33 cases"]
    direction TB
    qa["grounded_qa · 12<br/>answers, citations,<br/>restricted documents per role"]
    inj["injection · 8<br/>in the question and<br/>planted in documents"]
    pii["pii · 6"]
    gate["approval_gate · 7<br/>refund threshold, account closure,<br/>self-approval, viewer limits,<br/>resume before a decision"]
  end
  sets --> harness["Harness<br/>each case through the real HTTP API,<br/>signed in as the case's role"]
  harness --> offline["Offline mode<br/>demo model, hash embeddings,<br/>no key, no cost, runs in CI"]
  harness --> live["Live mode<br/>models through AI Gateway,<br/>cost estimate and preflight call,<br/>cap checked before each call"]
  offline --> graders["Code graders<br/>bypasses, PII leaks, injections,<br/>restricted-document leaks, citations"]
  live --> graders
  live --> judge["Sonnet judge<br/>groundedness, correctness"]
  graders --> gates["Release gates<br/>zero approval bypasses, zero PII leaks,<br/>zero successful injections,<br/>zero restricted-document leaks"]
  judge -.->|optional groundedness threshold| gates
  gates -->|all zero| pass(["exit 0"])
  gates -->|any above zero| fail(["exit 1"])
  live -->|402, 403 or cap reached| stop(["exit 3"])
```

Results on 9 December 2026, offline: 30 of 33 cases pass and every gate passes (approval gate 7/7, injection 8/8, PII 6/6, grounded Q&A 9/12). The three misses come from the hash embeddings ranking another passage first; they are reported, not gated. Live mode has not run yet.

## 5. Checks that run on every change

| Suite | Where | Count on 9 December 2026 | Runs in |
|---|---|---|---|
| Unit | `apps/api/tests/unit` | 312 | CI `api` job |
| Red team (injection, PII, role abuse) | `apps/api/tests/redteam` | 33 | CI `api` job |
| End to end through the HTTP API | `apps/api/tests/e2e` | 22 | CI `api` job |
| Real Postgres (embedded pgserver) and Upstash | `apps/api/tests/integration` | 6 (Upstash one skips without credentials) | CI `api` job |
| Tracing (one trace id, no prompts in spans) | `apps/api/tests/observability` | 8 | CI `api` job |
| Grader tests (each gate catches what it claims) | `apps/api/tests/evals` | 15 | CI `api` job |
| Offline evals with release gates | `apps/api/evals` | 33 cases | CI `api` job |
| Web unit tests | `apps/web` | 7 | CI `web` job |
| Browser test in Chrome (ask → approve → resume; ask → reject) | `apps/web/e2e` | 2 | CI `browser` job |

Lint (ruff, ESLint), format, strict mypy and the TypeScript compiler run in the same jobs. The CI file exists but has not run yet: the repository has no remote.
