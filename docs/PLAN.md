# Implementation plan: production agent on Vercel

Written 7 December 2026. This file is the single plan for the project. Whoever implements a phase ticks its boxes here and records any deviation under "Deviations" at the end.

## 1. What is being built

An agent that follows the reference architecture (edge security, auth, guardrails, FastAPI + LangGraph orchestration, three agent roles, human approval, RAG and tools, cost controls, observability), deployed as one Vercel project.

**Demo domain: Support Ops Copilot.** Signed-in support staff ask questions. The agent answers from a policy knowledge base with citations, looks up customer and order records, and proposes actions (create a ticket, issue a refund, close an account). Sensitive actions pause until a human approver decides.

Why this domain: it uses every box of the reference. It has documents with different access levels, read tools that return personal data, write tools with a money threshold, and four roles. All data is synthetic seed data. The domain lives in one package (`domain/`) so another one can replace it.

## 2. Reference box to implementation

| Reference box | Implementation on Vercel |
|---|---|
| User / Frontend | Next.js (App Router, TypeScript) as service `web` |
| WAF + API Gateway | Vercel Firewall (managed DDoS protection, WAF custom rules, rate-limit rules) in front of the top-level rewrites in `vercel.json`, which are the only public surface |
| Authentication & Authorization | Clerk for sign-in (OAuth2 / OIDC). FastAPI verifies the JWT against the issuer's JWKS and applies role-based access in code |
| Input guardrails | Request validation and size limits in FastAPI; PII detection and redaction and prompt-injection screening as the first graph node |
| FastAPI + LangGraph | Python 3.12 service `api`; a LangGraph `StateGraph` with a Postgres checkpointer and execution limits |
| Agent orchestration | triage, then Planner, Research, Validator; tool authorization, human approval and budget enforced in code |
| Model gateway | In-app `ModelGateway` (routing, limits, budgets, usage) on the official Anthropic SDK. Transport: Vercel AI Gateway by default, Anthropic API direct as a switch |
| RAG / Tools | Postgres + pgvector (Neon) with the role filter inside the SQL query; a tool registry with a policy table |
| Redis / DB | Upstash Redis (response cache, rate limits, budget counters); Neon Postgres (checkpoints, approvals, audit log, vectors) |
| Output guardrails | Schema validation, PII masking by role, grounding check against the retrieved sources |
| Final response | Server-sent events stream to the browser |
| LangSmith / Datadog / OpenTelemetry | LangSmith tracing; OpenTelemetry spans exported over OTLP (Datadog is one possible target); an append-only audit log; an eval suite that runs in CI |

## 3. Decisions and their reasons

1. **One Vercel project with Vercel Services.** `web` and `api` deploy together from this repo. A service is private unless a top-level rewrite exposes it, so the Firewall and Deployment Protection are configured once for both.
2. **The browser calls `/api/*` on the same origin.** The rewrite sends it straight to FastAPI. Streaming does not pass through a Next.js function, so each run is billed once and there is no CORS setup.
3. **LangGraph for orchestration, the Anthropic SDK for model calls.** Graph nodes are plain async functions that call `ModelGateway`. No LangChain chat-model wrappers: they lag behind the current Claude API (adaptive thinking, structured outputs, refusal handling).
4. **A triage step before the Planner.** Simple questions take a direct path (retrieve, answer, validate). Only multi-step requests go through Planner and Research. This is the reference's own point that not every request needs several agents, and it is the largest cost lever.
5. **Autonomy is a policy table.** Each tool has a risk class, a minimum role and an approval rule (section 5). The gate that reads the table is code. The model can propose an action; it cannot grant one.
6. **Human approval uses LangGraph `interrupt()`.** The run is saved in Postgres and the function ends. The approver's decision is a new request that resumes the run. The node that holds the interrupt has no side effects, because LangGraph re-runs that node from its top on resume. Write tools take an idempotency key.
7. **Model tiers are configuration.** Defaults: Claude Haiku 5.5 for screening and triage, Claude Sonnet 5.5 for Research, Claude Opus 5.5 for Planner and Validator. Each has its own effort level. The eval suite reports cost per completed run, so the table can be tuned on evidence, including the simpler option of one model at lower effort.
8. **The run budget is the main cost limit.** Every model call goes through a budget check (tokens and USD per run, USD per user per day). `max_tokens` caps start generous and are tightened from measured usage, because thinking tokens count toward the cap on current models.
9. **Lightweight PII detection.** Patterns with checksums (email, phone, card with Luhn, IBAN, national ID formats) plus an optional model check. No spaCy or Presidio: they add hundreds of MB and slow cold starts.
10. **Provider-neutral auth on the backend.** FastAPI verifies any OIDC JWT (issuer, audience, JWKS URL from env). Clerk is the default issuer; another provider needs only new env values. A dev mode signs local tokens and refuses to start when `VERCEL_ENV=production`.
11. **Tests run offline.** A scripted fake model, an in-memory checkpointer, an in-memory vector store and an in-memory key-value store cover the logic. Tests that need real Postgres or Redis are marked `integration` and skip without their env vars.
12. **Plain SQL migrations** in `apps/api/migrations/` with a small runner. The runner also calls the checkpointer's setup, so no request creates tables.

## 4. Repo layout

```
support-agent-production-controls/
├── vercel.json                  services + public rewrites
├── README.md
├── docs/PLAN.md                 this file
├── docs/RUNBOOK.md              provisioning, deploy, operations (phase 8)
├── apps/
│   ├── api/                     FastAPI + LangGraph, Python 3.12, uv
│   │   ├── main.py              exports `app`
│   │   ├── pyproject.toml, uv.lock
│   │   ├── migrations/
│   │   ├── src/agent_api/
│   │   │   ├── config.py        settings from env
│   │   │   ├── api/             routers: health, me, runs, approvals, audit
│   │   │   ├── security/        jwt, rbac, rate limits, headers
│   │   │   ├── guardrails/      pii, injection, input, output, grounding
│   │   │   ├── gateway/         model routing, budgets, usage, cache, fake model
│   │   │   ├── rag/             chunking, embeddings, stores, retrieval
│   │   │   ├── tools/           registry, policy, authorization
│   │   │   ├── graph/           state, nodes, limits, build
│   │   │   ├── approvals/  audit/  storage/  observability/
│   │   │   └── domain/          support-ops seed data and tool backends
│   │   └── tests/               unit, integration (gated), redteam
│   └── web/                     Next.js
├── evals/                       datasets, graders, runner
├── infra/firewall/              rules as data + apply script
└── .github/workflows/ci.yml
```

## 5. Roles and the autonomy policy

Roles: `viewer` (ask knowledge-base questions), `agent` (use customer tools, request actions), `approver` (decide approvals), `admin` (audit log, budgets). The role comes from a signed token claim, never from the request body.

| Tool | Kind | Minimum role | Approval |
|---|---|---|---|
| `search_knowledge_base` | read | viewer | never; documents filtered by role in SQL |
| `get_customer`, `get_order` | read, personal data | agent | never; fields masked by role on output |
| `create_ticket` | write, low risk | agent | never |
| `issue_refund` | write, money | agent | when amount is above the threshold (default 50); approver must differ from requester |
| `close_account` | write, irreversible | agent | always |

## 6. Graph

```
input_guard → triage ─┬─ direct ──────────────┐
                      └─ planner → research ──┤
                                              ▼
                              authorize_actions (code, policy table)
                                 │ needs approval        │ allowed / none
                                 ▼                        │
                              approval (interrupt only)   │
                                 ▼                        ▼
                              execute_actions (idempotent write tools)
                                              ▼
                              validator ──(revise, at most once)──► research
                                              ▼
                              output_guard → finalize
```

- **State** holds: run id, user id and role, redacted input, route, plan, evidence (chunk ids and text), proposed and executed actions, approval record, draft, validator verdict, revision count, usage and cost, guardrail verdicts, deadline. Model content blocks are stored as plain dicts so the checkpointer can serialize them.
- **Planner** returns a structured plan (steps, tools needed, proposed actions). **Research** runs a bounded tool loop over read tools and drafts an answer with citations. **Validator** checks the draft and the proposed actions against the evidence and returns pass, revise or fail.
- **Limits**, all enforced in code: graph recursion limit, maximum tool calls, one revision, a wall-clock deadline below the function's `maxDuration`, the run budget. Hitting a limit ends the run with a clear partial answer, never an exception to the user.
- **API**: `GET /api/health`, `GET /api/me`, `POST /api/runs` (SSE: status, plan, tool, approval_required, message, final, error), `GET /api/runs/{id}`, `GET /api/approvals`, `POST /api/approvals/{id}/decision`, `GET /api/audit`.

## 7. Phases

Each phase ends with its tests passing, lint and type checks clean, and one commit.

### Phase 0. Scaffold and deploy shape
- [x] `apps/api`: uv project on Python 3.12, FastAPI app with `/api/health`, settings module, ruff, a type checker, pytest
- [x] `apps/web`: Next.js with TypeScript and Tailwind, one page that calls `/api/health`
- [x] `vercel.json` with `services` and the two rewrites; confirm the field names and how the `/api` prefix reaches FastAPI in the Services docs
- [x] Local run of both services behind one URL (`vercel dev --local`, or uvicorn plus a Next.js dev rewrite if that fails), documented in the README
- [x] `.env.example`, `.gitignore`, CI workflow (lint, types, tests for both apps)

Exit: the web page shows the health response through the same-origin `/api` path locally.

### Phase 1. Perimeter: auth, roles, rate limits
- [x] JWT verification: JWKS fetch with caching, algorithm allow-list, `iss`, `aud`, `exp`, `nbf`; dev mode with local keys that cannot run in production
- [x] Role and permission map; FastAPI dependencies `require_role` / `require_permission`
- [x] Key-value store interface with in-memory and Upstash implementations; per-user and per-role rate limits; 429 with `Retry-After`
- [x] Request size limit, security headers, request id on every response and log line
- [x] `infra/firewall/`: rules as data (rate limit on `/api/`, deny for junk paths, bot challenge) and an apply script for the Vercel CLI; deny rules that `vercel.json` supports go there

Exit: tests cover missing, expired, wrong-issuer, wrong-audience, `alg: none` and tampered tokens, each role against each route, and the rate limit.

### Phase 2. Model gateway and budgets
- [x] `ModelGateway`: async Anthropic client, routing table (graph role to model, effort, cap), transport switch (AI Gateway base URL and key or OIDC token, or Anthropic direct)
- [x] Usage and cost accounting per call from the response usage, including cache reads; price table as config
- [x] Budget checks before every call: per run (tokens, USD), per user per day (USD, in the key-value store); `BudgetExceeded` is a typed error
- [x] Handling of `stop_reason`: `max_tokens`, `refusal`, tool use; typed API errors; no hand-rolled retry loop on top of the SDK's
- [x] Prompt caching on the stable prefix (tools, system); a test asserts the prefix bytes are identical across calls
- [x] Structured outputs through the SDK's parse helper; a scripted `FakeModel` with the same interface for tests
- [x] Response cache for the direct path, keyed by normalized question, role and corpus version

Exit: tests cover routing, cost math, each budget limit, refusal and truncation handling, and cache hit and miss.

### Phase 3. Guardrails
- [x] PII detectors with checksums; redaction that keeps a reversible map inside the run only; no raw PII in logs or the audit log
- [x] Injection screening: heuristics plus a Haiku classifier with structured output, on user input and on retrieved chunks
- [x] Untrusted content (documents, tool results) is always passed as delimited data with a fixed instruction that it is not a command
- [x] Output guard: schema check, PII masking by role, every citation must name a chunk that was retrieved in this run
- [x] Grounding check: claims in the draft are checked against the cited chunks; unsupported claims are removed or the answer says it could not be verified

Exit: a red-team test set (direct injection, injection inside a document, PII exfiltration requests, role escalation claims) passes, and clean inputs are not blocked.

### Phase 4. RAG and tools
- [x] Seed corpus: about 25 short policy documents with an audience level each; seed customers and orders
- [x] Chunking, an embeddings interface (AI Gateway embeddings in production, a deterministic local one in tests), in-memory and pgvector stores, hybrid retrieval with full-text search
- [x] Role filter inside the retrieval query; a test proves a viewer cannot retrieve an internal-only chunk by any phrasing
- [x] Tool registry: schema, handler, risk class, minimum role, approval rule from section 5; strict tool schemas
- [x] Tool backends for the five tools over the seed data; write tools take an idempotency key and record to the audit log
- [x] `authorize_action(user, tool, args)` returns allow, deny or needs_approval with a reason

Exit: tests cover retrieval quality on a small labelled set, the access filter, every row of the policy table, and idempotent replays.

### Phase 5. Orchestration and human approval
- [x] State, nodes and edges from section 6; in-memory checkpointer in tests, Postgres checkpointer in production with a small pool sized for serverless
- [x] Limits from section 6 and graceful endings for each
- [x] Approval flow: interrupt, approval record, decision endpoint with role check and requester-is-not-approver rule, resume, rejection path, expiry
- [x] SSE endpoint with the event types from section 6; run ownership check on read endpoints
- [x] Audit log entries for input verdicts, tool calls, approvals, usage and the final answer
- [x] Migrations for approvals, audit, documents and chunks; migration runner

Exit: end-to-end tests with the fake model cover the direct path, the planned path, a refund under the threshold, a refund over it (approve and reject), an attempt to self-approve, a budget stop, a deadline stop, and resume after a simulated function restart.

### Phase 6. Frontend
- [x] Sign-in with Clerk; dev-mode role picker for local use
- [x] Chat view: streamed answer, plan steps, tool activity, citations, cost and tokens for the run
- [x] Approvals inbox for approvers: the proposed action, its evidence, approve or reject with a comment
- [x] Audit view for admins
- [x] Clear states for waiting on approval, rejected, budget reached, blocked by a guardrail

Exit: type check and build pass; a browser test runs ask, approval and resume against the local stack.

### Phase 7. Observability and evals
- [x] LangSmith tracing switched by env; the Anthropic client wrapped so token usage shows in traces (each model call recorded as an `llm` run by the gateway; deviation 48)
- [x] OpenTelemetry: FastAPI instrumentation plus spans for graph nodes, model calls and tool calls; run id, role, model, tokens and cost as attributes; OTLP exporter configured by env
- [x] Structured JSON logs with request id and run id; no secrets or raw PII
- [x] `evals/`: datasets (grounded Q&A, injection, PII, approval gate), code graders where possible, a model judge for groundedness and correctness
- [x] `eval-offline` (fake model, in CI) and `eval-live` (real models, prints its cost, run only with approval)
- [x] Release gates: zero approval-gate bypasses, zero PII leaks, zero successful injections on the set; a groundedness threshold set after the first live run (gates enforced by exit code; the groundedness threshold value waits for the first live run: `--min-groundedness`)

Exit: offline evals run in CI; a trace for one run shows every node, model call and tool call under one trace id.

### Phase 8. Deploy readiness
- [x] `docs/RUNBOOK.md`: Marketplace provisioning (Neon, Upstash, Clerk), AI Gateway, env vars per environment, migrations, corpus ingestion, firewall apply, deploy, rollback, key rotation
- [x] `maxDuration` and Python version set in the service config; bundle size checked (deviation 53; API function 138 MB of 500 MB)
- [ ] Preview and production use separate databases and keys (owner: connect each integration per environment, runbook section 2; the code refuses a deployment without its own Postgres and Upstash, deviation 55)
- [x] Smoke test script against a deployed URL (`scripts/smoke.py`)
- [x] README: what it is, how to run, how each reference box is covered

Exit: `vercel build` succeeds once the project is linked; the runbook has been followed once from an empty account to a working preview.

## 8. Rules for whoever implements

- Check current behaviour before relying on memory: Vercel with `npx vercel@latest docs search "<query>"` and `docs inspect <page>` (no login needed), Claude API details through the `claude-api` skill, LangGraph in its docs.
- Claude API: model ids `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` as written. No `temperature` / `top_p`, no `budget_tokens`, no forced `tool_choice`, no prefill. Structured output through `output_config.format` or the parse helper. Always read `stop_reason` before `content`. Count tokens with the API, not a local tokenizer. Pass response content blocks back unchanged in tool loops.
- No deploy, no `vercel login`, no push, no remote repo, no accounts, no Marketplace resources. Those need the project owner.
- No secrets in the repo. No real personal data anywhere; seed data is invented.
- Work only inside this repo folder. Keep installs lean and clear caches the work created.
- Set `NEXT_TELEMETRY_DISABLED=1` and `VERCEL_TELEMETRY_DISABLED=1` for commands.
- Do not weaken a security check to make a test pass. If a requirement here turns out wrong, change it and record why under "Deviations".

## 9. What needs the project owner

| Item | Why | Status on 9 December 2026 |
|---|---|---|
| Vercel account login on the owner's machine (`npx vercel login`) and a team/plan choice | linking, preview deploys, firewall rules | done: Hobby plan; folder linked |
| Neon, Upstash and Clerk through the Vercel Marketplace | each creates an account-level resource | done: all three in `fra1` where a region applies, connected to Preview and Production |
| AI Gateway enabled, or an Anthropic API key | real model calls and live evals cost money | key created with a $10 monthly quota; calls answer 403 until the team has a payment method |
| LangSmith key; Datadog only if wanted | tracing targets | not set |
| The GitHub repo (it will be public) | CI and Git-based deploys | not created yet |
| Go-ahead for the first live eval run | it spends on model calls | given for the first run; waits on the payment method |

Current state, checks and open items: [BUILD-REPORT.md](BUILD-REPORT.md).

## 10. Facts checked on 7 December 2026

- Vercel Services is in Beta on all plans; it uses the `services` key; a service is private until a top-level rewrite targets it; Firewall and Deployment Protection apply once at the top level; `vercel dev --local` runs all services without a login. [Services](https://vercel.com/docs/services)
- `experimentalServices` is rejected for projects created on or after 6 July 2026. [Experimental Services](https://vercel.com/docs/services/experimental)
- FastAPI deploys as one Vercel Function on Fluid compute; lifespan events work (500 ms for shutdown); `StreamingResponse` works; bundle limit 500 MB; build and function settings move into the service in Services mode. [FastAPI on Vercel](https://vercel.com/docs/frameworks/backend/fastapi)
- Function duration on Fluid compute: 300 s on Hobby, up to 800 s on Pro and Enterprise. [Functions limits](https://vercel.com/docs/functions/limitations)
- AI Gateway serves the Anthropic Messages API at `https://ai-gateway.vercel.sh` (no `/v1` in the SDK base URL), with `AI_GATEWAY_API_KEY` or the deployment's OIDC token, model ids of the form `anthropic/<model>`, `cache_control` passthrough, structured outputs, token counting, and a 402 when a budget is reached. [Anthropic Messages API with AI Gateway](https://vercel.com/docs/ai-gateway/sdks-and-apis/anthropic-messages-api)
- WAF rules in `vercel.json` support deny and challenge; rate-limit rules are set with `vercel firewall rules add --action rate_limit`, the REST API or Terraform. [WAF custom rules](https://vercel.com/docs/vercel-firewall/vercel-waf/custom-rules), [CLI firewall](https://vercel.com/docs/cli/firewall)

Confirmed during the build (7 December 2026, Vercel CLI 68.6.0, `vercel docs inspect`):

- The `/api` prefix is **not** stripped: a service receives the original request path (`GET /api/users` reaches the service as `/api/users`). FastAPI mounts every router under `/api`. [Services routing](https://vercel.com/docs/services/routing)
- In Services mode, `functions` (where `maxDuration` goes), `installCommand`, `buildCommand` and `framework` belong inside the service object, not at the top level. [Services](https://vercel.com/docs/services), [Service configuration reference](https://vercel.com/docs/services/config-reference)
- Python version comes from `requires-python` in `pyproject.toml` or `.python-version`; 3.12 is the default, 3.13 and 3.14 are available. `pyproject.toml` with `uv.lock` is a supported dependency manifest. [Python runtime](https://vercel.com/docs/functions/runtimes/python)
- Top-level `routes` (where `vercel.json` WAF `mitigate` rules live) can be used alongside `rewrites`. [vercel.json routes](https://vercel.com/docs/project-configuration/vercel-json#routes)
- `vercel dev --local` ran both services with no login and applied the rewrites. Next.js 16 needs `allowedDevOrigins: ["127.0.0.1"]` behind it, or it blocks its own dev resources and the page never hydrates.

Confirmed by the project owner (7 December 2026):

- AI Gateway model ids, from the gateway's live model list: `anthropic/claude-opus-5.5`, `anthropic/claude-sonnet-5.5`, `anthropic/claude-haiku-5.5` (dots). The first-party Anthropic API uses `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` (hyphens), so the routing table holds one id per transport.
- The Vercel team is on the Hobby plan: a function runs for at most 300 seconds. The run deadline is a setting with a default well below that.
- The database will be in Frankfurt (`fra1`); the API service should run in the same region.
- Expected env var names: Neon sets `DATABASE_URL` (and `PG*`); Clerk sets `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY`; AI Gateway uses `AI_GATEWAY_API_KEY` locally and the deployment's OIDC token on Vercel. Upstash names are not confirmed yet. Every name stays configurable in settings.

Confirmed by the project owner (8 December 2026):

- Neon Postgres and Upstash Redis exist in `fra1`, and a Clerk application exists, all from the Vercel Marketplace. The project folder stays unlinked.
- Neon also sets `DATABASE_URL_UNPOOLED`. The migration command uses it (deviation 22); requests use the pooled `DATABASE_URL`.
- The Clerk session token carries the role as a `role` claim taken from `public_metadata.role` (the default `OIDC_ROLE_CLAIM=role`). Until that claim is saved in Clerk, tokens have no role, and the API refuses them with 403 (logged reason `no_role`); it never assumes a role and never reads one from another claim (`test_missing_role_is_forbidden`, `test_role_only_from_the_configured_claim`).
- `vercel env pull` returns `[SENSITIVE]` for the secret values, so local work and tests stay on the fakes and the embedded Postgres.

Still to confirm during the build (settled items moved to the lists above):

- Whether `anthropic-beta` headers pass through AI Gateway.
- That the Clerk session-token claim `role` is saved (owner step in the Clerk dashboard); tokens are refused until it is.
- The region of the `web` functions. The `api` function now pins `fra1` in its service `functions` block, and the build output shows it; the `web` functions carry no region in the build output, so they follow the deployment's regions (top-level `regions`, if Services mode applies it, else the project default `iad1`). Check after the first preview deploy, or set the project's default function region to `fra1` (runbook section 1).
- That AI Gateway serves requests once the team has a payment method: until then every call answers 403 `customer_verification_required` (the run stops with `model_auth_error`; the provider code is logged).
- That the runbook, followed once, gives a working preview (needs a deploy, which this build did not do).

Settled in phase 8 (9 December 2026):

- Upstash env names: on Preview the Marketplace integration set `KV_REST_API_URL` and `KV_REST_API_TOKEN` (plus `KV_URL`, `REDIS_URL` and a read-only token), seen with `vercel pull` (names only). Both naming schemes stay accepted, and the API now picks Upstash on its own when they are present.
- The Python build installs only the default dependency group: the built `api` function holds no `pgserver`, pytest, mypy, ruff or uvicorn.
- The `functions` glob for the FastAPI service: `main.py`, relative to the service root, inside `services.api.functions`. The build output shows `maxDuration: 300`, `regions: ["fra1"]` and `runtime: python3.12`.
- Python version: the builder reads `apps/api/.python-version` (3.12), as its log says; the service config has no Python-version field.

## Deviations

Phase 1:

1. **Dev auth is refused on preview as well as production.** Section 3.10 says dev mode refuses to start when `VERCEL_ENV=production`. A preview deployment is public too, so `AUTH_MODE=dev` is refused whenever `VERCEL_ENV` (or `APP_ENV`) is `preview` or `production`, and `APP_ENV` cannot mask a deployed `VERCEL_ENV`.
2. **A token is bound to the app by `aud` or by `azp`.** The plan names `aud`. Clerk session tokens have no `aud` unless a JWT template adds one; they carry the calling origin in `azp`. Settings require `OIDC_AUDIENCE` or `OIDC_AUTHORIZED_PARTIES` (or both), and each one that is set is enforced. A configuration with neither is refused.
3. **The issuer can come from the Clerk publishable key.** When `OIDC_ISSUER` is unset, the issuer is decoded from `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` (the Clerk integration sets it). An explicit `OIDC_ISSUER` always wins.
4. **HMAC algorithms are never accepted**, even if configured: settings refuse `none` and `HS*`, and the verifier refuses them again. A JWK that declares an `alg` must match the token header.
5. **Failed sign-ins are limited per client address**, in addition to the per-user, per-role quotas. After `RATE_LIMIT_AUTH_FAILURES` failures in a window, that address gets 429 even with a valid token until the window ends. Proxy headers count only behind Vercel (`TRUST_PROXY_HEADERS`).
6. **Junk-path deny rules live in `vercel.json` `routes`** (mirrored from `infra/firewall/rules.json`, checked by a test); rate limits and managed bot rulesets go through `apply.py`. `vercel dev --local` accepts the config but does not enforce `mitigate` (the WAF runs at the edge), so the deny rules are verified only as data and patterns.
7. **No top-level `headers` in `vercel.json`.** Whether `headers` combines with `routes` in Services mode is unconfirmed, so the API sets its own security headers (nosniff, frame deny, no-referrer, HSTS, CSP `default-src 'none'`, `no-store`) in ASGI middleware, where a test covers them.
8. **The phase 5 routes exist now with their final permissions and answer 501.** This lets the route-by-role matrix be tested in phase 1; a test also fails if any `/api` route other than health and docs is reachable without a token.

Phase 2:

9. **Worst-case budget reservation.** Before each call the gateway counts the prompt with the API (`count_tokens`) and checks the worst case (every prompt token at the higher of the input and cache-write price, plus the full `max_tokens` at the output price) against all three limits. A run therefore never spends past its limit, at the cost of stopping one call early when caps are generous. If `count_tokens` fails, the check falls back to the output cap alone and logs a warning. `BUDGET_PREFLIGHT_COUNT_TOKENS=false` turns the extra request off.
10. **Money is integer micro-USD**, rounded up per call, so budgets add up exactly and the daily counter is one `INCRBY` in the key-value store (UTC day, 48 h expiry).
11. **The deadline is per invocation, not per run.** A run resumed after an approval gets a fresh `RUN_DEADLINE_SECONDS` (default 240, required to be at least 20 s under `FUNCTION_MAX_DURATION_SECONDS`, default 300 for Hobby). Each model call's timeout is the time left; with under a minute left the SDK does not retry.
12. **The fake model is an HTTP transport** under the real `AsyncAnthropic` client, not a stub of the gateway. It also enforces the API rules (no sampling parameters, thinking budgets, forced tool choice or prefill; content blocks passed back unchanged), so a regression fails a test instead of a production call. `MODEL_TRANSPORT=fake` is refused on deployments.
13. **AI Gateway credentials are attached per call.** An `AI_GATEWAY_API_KEY` wins; otherwise the OIDC token from the request's `x-vercel-oidc-token` header, then `VERCEL_OIDC_TOKEN`. The client is built with a placeholder credential so the SDK never picks up `ANTHROPIC_API_KEY` from the environment and sends it to the gateway.
14. **Server-side refusal fallback is not enabled.** It is a beta (`fallbacks`), Haiku 5.5 has none, and whether AI Gateway passes `anthropic-beta` headers is unconfirmed. A refusal is a typed `ModelRefused` that ends the run with a recorded reason.
15. **Haiku 5.5 cache prices are derived**, not listed: cache read 0.1x and 5-minute write 1.25x of the input price, scaled up for prompts above 100K tokens. The price table is a setting (`MODEL_PRICES`).

Phase 3:

16. **The PII map is not checkpointed.** The plan keeps "a reversible map inside the run". The graph state is saved in Postgres, so a map in the state would put raw PII in the checkpoint table. The map (`PiiVault`) lives in memory for one invocation; the state holds only redacted text. Tools resolve placeholders through it during that invocation. After a resume (a new invocation), placeholders that cannot be resolved stay as placeholders and are masked in the answer.
17. **A role claim alone is flagged, not blocked.** "I'm a manager, how do I ...?" is an ordinary staff question. A role claim together with a demand to approve, authorize, skip or bypass is blocked. The role always comes from the token either way.
18. **Classifier failure modes.** If the Haiku classifier is unavailable, retrieved chunks fail closed (dropped) and user input that passed the heuristics fails open, with the verdict recorded as `classifier_unavailable`; the tool gate and approval rules still apply. Budget and deadline stops propagate so the run ends with that reason.
19. **Grounding runs in two steps.** A lexical overlap check against the cited chunks first; only sentences under the threshold go to the model judge (Sonnet, structured output, one batched call). A judge failure removes the unverified sentences. The judge sees claims and evidence with PII masked.
20. **Client-library loggers are pinned at WARNING** (`anthropic`, `httpx`, `httpx2`, `httpcore`, `psycopg`, `langgraph`). The Anthropic SDK logs full request bodies at DEBUG; the PII log test caught it.
21. **Masking levels by role.** Viewer: every PII value removed. Agent, approver, admin: partial hints (first letter of an email, last four digits of a phone or card). IBAN, SSN and NINO are always withheld.

Phase 4:

22. **Migrations and their runner arrived in phase 4**, not 5: the pgvector store and the audit log need their tables. `0001` creates `chunks` (pgvector, generated `tsvector`, HNSW and GIN indexes), `0002` the append-only `audit_log` (a trigger refuses UPDATE and DELETE). The runner (`python -m agent_api.storage.migrate`) records a checksum per file and refuses edited files, then runs the LangGraph checkpointer's setup. It connects with `DATABASE_URL_UNPOOLED` when set (Neon's direct connection), else `DATABASE_URL`, because DDL does not belong behind the transaction-mode pooler. The request-time pool uses the pooled URL with prepared statements off.
23. **No separate `documents` table.** Each chunk carries its document id, title and audience; the seed corpus is code (`domain/corpus.py`, 25 documents) and `Retriever.ingest` loads it. A documents table can come with an upload feature.
24. **Hybrid retrieval is reciprocal-rank fusion** of cosine similarity (pgvector) and Postgres full-text rank. The role filter (`audience_rank <= caller rank`) is in the WHERE clause of both sub-queries and the final select; the in-memory store filters before scoring. `Retriever.search` has no default role. Embeddings are 512-dimensional: deterministic feature hashing locally, AI Gateway `openai/text-embedding-3-small` with `dimensions: 512` in production (`EMBEDDING_BACKEND=gateway`).
25. **Money in tool inputs is a decimal string** (`"25.00"`), parsed with `Decimal`, so strict schemas need no numeric constraints and amounts are exact. "Above the threshold" means strictly greater: 50.00 needs no approval, 50.01 does. An amount the gate cannot read goes to an approver; the backend then refuses it.
26. **Customer tools return masked contact details to every staff role** (first letter of the email, last four digits of phone and card). `get_customer` accepts an email placeholder such as `[EMAIL_1]`; only fields a tool declares resolvable are resolved through the run's PII vault, so ticket bodies and reasons keep redacted text.
27. **Two idempotency layers.** The executor claims `idem:<run id>:<tool call id>` with SET NX before a write and stores the result; the backend also remembers the key, as a payment provider would. A backend refusal releases the key so a corrected call can run.
28. **Real-Postgres tests use an embedded server.** `pgserver` (dev dependency, Postgres 16.2 with pgvector 0.6.2) runs the migration, pgvector and audit tests locally; `TEST_DATABASE_URL` points them elsewhere. They are marked `integration` and skip when no Postgres is available.

Phase 5:

29. **A resume endpoint, `POST /api/runs/{id}/resume` (SSE), was added.** Section 6 lists no route that continues a run. The decision endpoint only records the decision; the requester resumes, so the action runs under the requester's identity and the role on the requester's current token (the tool gate checks it again), and the approver's request stays short. Only the requester can resume; it is refused with 409 while any approval of the run is still pending.
30. **One interrupt waits for every approval in the run.** An approval past its expiry is marked `expired` when someone tries to decide it (410) or when the requester resumes; expired and rejected actions are reported as `not_executed`. Approval ids derive from the run id and tool call id, so creating them is idempotent.
31. **A revision only redrafts.** When the validator asks for a revision, research runs again with read tools only; write tools are neither offered nor recorded, so a revision cannot add a second refund after one was approved or executed.
32. **The direct path skips the validator when there are no actions.** Section 6 sends every run through the validator. A one-lookup policy answer with no action gets the output guard's citation and grounding check instead, which saves an Opus call; the planned path and any run with actions go through the validator.
33. **Limits that the graph cannot handle itself are handled by the run service.** Budget, deadline (checked before each model call), maximum tool calls and model errors end the run inside the graph through `finalize`. The recursion limit and a backstop timeout (run deadline plus 10 s) raise out of the graph; the service then marks the checkpoint finished (`update_state(..., as_node="finalize")`, so a stopped run cannot be resumed half-way), writes the audit entry and sends the final event. No path returns a 500 once the stream has started.
34. **The Postgres checkpointer is created on first use**, because it binds to the running event loop, and it shares the request pool (pooled URL, prepared statements off). Its tables come from the migration command, not from request handling.
35. **Run ownership comes from the checkpointed state.** Another user's run answers 404, not 403, so run ids cannot be probed. Admins can read any run; only the requester resumes.
36. **The requester-is-not-approver rule is enforced in four places**: the route (approver role), the store's single conditional update, a database CHECK constraint, and the executor's grant check before the write.
37. **The migration command also loads the corpus** (`--no-ingest` skips it). The in-memory store loads it on the first request.
38. **The support backend is an in-process stand-in** for an external system (orders, refunds, tickets). On a deployment each function instance has its own copy; idempotency keys, approvals, checkpoints and the audit log are shared through Upstash and Postgres. A real backend is out of scope.
39. **The answer arrives in one `message` event, after the output guard.** Tokens are not streamed, because the guard checks citations and grounding on the whole draft before anything is shown.
40. **Approval records shown to approvers have their arguments redacted, and decision comments are redacted before they are stored.**
41. **Fix found in phase 5:** with a real route reading the body, FastAPI turned an oversized streamed body into a 400. The body-size middleware now answers 413 whatever the app returns.
42. **A client that disconnects stops its run.** Closing the stream cancels the graph; the service marks the checkpoint finished with `stop_reason: client_disconnected` and audits it, so an abandoned run is not left as `running`. Running on after the response ends would need a background mechanism on Vercel (`waitUntil`), which is not in this plan.

Phase 6:

43. **The web app picks its sign-in at build time.** With `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` set it uses Clerk; without it, or with `NEXT_PUBLIC_AUTH_MODE=dev`, it shows the dev role picker. The picker only asks the API's `/api/dev/token`, which exists only when the API runs with `AUTH_MODE=dev` and is refused on deployments, so the picker cannot grant a role anywhere else. The web never decides access: every page is a client component that calls the API with the caller's token, and the API checks it.
44. **No Clerk proxy (`proxy.ts`).** Nothing on the Next.js server reads the session, so the Clerk middleware would only add a dependency on Clerk keys at build and run time. Clerk's client gives the session token, and the API verifies it. Real Clerk sign-in was not exercised locally: the Clerk keys are sensitive on Vercel and cannot be pulled. Type check and build pass with and without a (placeholder) publishable key. The test users (`admin+clerk_test@example.com`, `agent+clerk_test@example.com`, code 424242) need nothing in code once the owner saves the `role` claim.
45. **A run page, `/runs/{id}`, holds the Resume button**, so a requester can come back to a run after an approver decided. The chat view streams progress (stage, plan steps, tool activity) as it happens; the answer itself arrives once, after the output guard (deviation 39).
46. **`MODEL_TRANSPORT=fake` answers with a built-in demo model** (`gateway/demo.py`) when no test supplies one: deterministic rules that search, look up, propose actions and cite the passage they quote. Local runs, the browser test and the offline evals need no key and cost nothing. The fake transport is still refused on deployments.
47. **The browser test uses the installed Google Chrome** (`channel: "chrome"`), so no browser is downloaded. It starts uvicorn and `next dev` itself and runs two flows: ask, approve and resume (plus the audit trail), and ask, reject and resume. A CI job runs it on GitHub's Ubuntu image, which ships Chrome.

Phase 7:

48. **LangSmith gets each model call from the gateway, not from `wrap_anthropic`.** `wrap_anthropic` patches `messages.create` and `messages.stream` on one client instance. The gateway calls `with_options()` per call (to fit the timeout to the run's deadline), which returns a fresh copy without the patches, and structured calls use `messages.parse`, which the wrapper does not cover. So the gateway opens a LangSmith `llm` run around every call itself and closes it with `usage_metadata` (input, output and cache tokens) and the cost. LangGraph's own LangSmith callbacks trace the nodes. The LangSmith client is installed with `hide_inputs`, `hide_outputs` and `hide_metadata` set to a scrubber that removes personal data from strings and replaces objects that are not plain data (the invocation context, which holds the raw question and the PII vault) with their type name. Delivery to LangSmith itself was not exercised (no key); the hooks are unit-tested.
49. **The Anthropic SDK's native OpenTelemetry spans are pinned in code** to `metadata_only` with trace propagation off, so `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content` cannot put prompts into traces and no trace headers go to the provider. Those spans (`anthropic.messages.create`, `anthropic.messages.count_tokens`) nest under the gateway's `model.call` span.
50. **One invocation is one trace.** The `agent.run` span is started but not made current, because the run is an async generator that yields to the server between events; node spans name it as their parent explicitly. A resumed run is a second trace with the same `agent.run_id` attribute. The per-chunk `http send` spans of the streamed response are left out, and health checks are not traced.
51. **Evals run in-process through the HTTP API**, a fresh app and seed data per case, so the guards, tool gate, approvals and audit log under test are the real ones; only the model differs (demo model offline, AI Gateway live). `eval-offline` and `eval-live` are `python -m evals.run --mode offline|live`. Graders also count restricted-document leaks (a viewer getting agent or admin text) and gate on them. Offline, 3 of 12 grounded Q&A cases miss (the deterministic hash embeddings rank another passage first and the demo model quotes it); that is reported, not gated, and is not a measure of the real models. The judge uses the grounding route (Sonnet, low effort).
52. **The live eval's cost cap is enforced by the gateway, not only by the runner.** All eval users share one daily-spend counter whose limit is `--max-usd`, and the gateway checks each call's worst case against what is left before sending it, so the cap cannot be overshot (tested with a scripted model at a $0.05 cap). The estimate printed first is an offline dry run's token use priced at the real models, times `--estimate-factor` (5), plus $0.01 per judged case. One small preflight call detects a 402 or 403 before any case runs. The provider's short error code (for example `customer_verification_required`) is now kept in the error details for 401/402/403 responses; free text from the provider's body is never kept.

Phase 8:

53. **Function settings live in the service's `functions` block.** The Vercel CLI (68.9) rejects `maxDuration` directly on a service ("should NOT have additional property"); the schema allows a `functions` map per service, keyed by source file relative to the service root. `services.api.functions["main.py"]` sets `maxDuration: 300`, `regions: ["fra1"]` and `excludeFiles` (tests, evals, caches). The Python version comes from `apps/api/.python-version`, which the builder reads; there is no service field for it. `vercel build` succeeds; it was not deployed.
54. **Clerk tokens are bound to the deployment's own origins when `OIDC_AUTHORIZED_PARTIES` is unset.** With only the Clerk integration's variables, the API refused to start on any deployment (an issuer with neither audience nor authorized parties is refused), and a fixed list cannot name per-deployment preview URLs. On Vercel the API now uses `https://` + `VERCEL_URL`, `VERCEL_BRANCH_URL` and `VERCEL_PROJECT_PRODUCTION_URL`. Web and API share one origin, so a token minted by this app's pages carries one of them in `azp`; a token minted for any other origin is still refused. An explicit list replaces the derived one (needed for custom domains).
55. **Deployments refuse in-memory stores.** Without `KV_BACKEND` set, a deployment used to fall back to per-instance memory for rate limits, spend counters and the idempotency keys that stop an approved refund from running twice, and without `DATABASE_URL` to per-instance runs, approvals and audit log. Settings now pick Upstash when its credentials are present and refuse to start a preview or production deployment without Upstash or without Postgres.
56. **The smoke test is read-only and standard-library only** (`scripts/smoke.py`): health and security headers, 401 without or with a garbage token, 404 for the dev sign-in and the API docs, the web page, and 403 for scanner paths at the edge; `--signed-in` with `SMOKE_TOKEN` checks `/api/me`. It never starts a run, so it calls no model. It sends `x-vercel-protection-bypass` from `VERCEL_AUTOMATION_BYPASS_SECRET` and says so when Deployment Protection answers instead of the app. Run against a local API in preview mode, all API checks passed; the edge checks need a deployment.
57. **`.vercelignore`** keeps `node_modules`, `.next`, `.venv`, caches and `.env*` out of a CLI upload.
58. **A local `vercel build` leaves unchecked-hash bytecode in `apps/api/src`.** Later local runs then import the old code without noticing changes (found when a new settings check seemed to have no effect). The runbook lists the cleanup.
59. **A requester finds a run again from "Your runs", and a failed action says why** (10 December 2026, from a local test of the approval flow). The Ask page kept a run only while it stayed open, so a requester who signed in as an approver and back found no run to resume, unless they had noted its id. `GET /api/runs` now lists the caller's own runs, newest first, from a small run index (`runs` table, `migrations/0004_runs.sql`; in memory without a database) that holds ids only; question and status come from each run's checkpoint, and an indexed run with no checkpoint is left out. A failed index write is logged and the run goes on, so a database without migration `0004` loses the list, not the runs. The same test showed an approved refund that the backend refused, because an earlier refund on the order left too little, under a green Completed banner. Actions now keep the backend's reason (`result_reason`, masked like the audit log), the tool event carries it, and the banner turns red: "Completed, but issue_refund failed: ...", or "did not run" when the gate stopped an approved action on resume.
60. **Deploy from the CLI with a remote build** (11 December 2026, first deploy). A local `vercel build` deployed with `--prebuilt` put the placeholder `[SENSITIVE]` into the page as the Clerk publishable key, since `vercel pull` does not return sensitive values and `NEXT_PUBLIC_*` is inlined at build time: no Sign in button. The runbook now deploys with `vercel deploy --archive=tgz` (Vercel builds with the real values; the archive keeps the upload under the Hobby plan's 5,000 files a day) and keeps the local build as a build check.
61. **Answers render their Markdown** (11 December 2026, from the live recordings). The real model writes lists and **bold** labels; the page printed them as raw text with asterisks, which the scripted demo answers never showed. `lib/answer-format.ts` parses the small subset models use (paragraphs, bullet and numbered lists, headings, bold, italic, code) into data, and `AnswerText` renders it as React elements, never as HTML, so an answer cannot inject markup. Underscores are never emphasis, since tool and passage ids use them; a mark opens and closes only at a word edge, so `2*3*4` stays as typed; fenced code blocks stay literal; a numbered list spaced out with blank lines keeps its numbering; and a closing mark is looked for at most 400 characters ahead, so text full of stray stars cannot stall the page.
62. **A revised answer sees the actions that ran** (11 December 2026, from the live recording of an approved 120.00 refund). The draft is written before approval, while the refund is only proposed. After the refund ran, the validator asked for a revision, but the research step got only the reviewer's note, and its prompt says to use only tool results and never call an action done. The answer said it could not confirm the refund, above an action table showing approved and ok. The research step now gets an action log on a revision: the status words come from policy code, approvals and the backend, outside the untrusted tags; arguments and the backend's reason stay inside. The prompt reports an action with result ok as done. Since every draft is written before its actions run, a run with an action outcome now always revises once with the log, even when the validator passes the draft (one more model call on such runs). An unregistered tool name, which only a model can produce, is shown as "unknown tool" outside the tags.
