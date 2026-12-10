# Runbook

How to provision, configure, deploy, check, roll back and rotate keys for Support Ops Copilot.
Everything here runs from the repository root unless a step says otherwise. Steps marked
**Owner** need the Vercel team owner (dashboard access, billing, Marketplace integrations).

Placeholders: `<preview-url>` and `<production-url>` are deployment URLs; nothing in this file
names a real account, team or resource.

## 0. What gets deployed

One Vercel project with two Services behind one origin (`vercel.json`):

| Service | Root | Runtime | Notes |
|---|---|---|---|
| `web` | `apps/web` | Node.js (project setting, 26.x at the time of writing) | Next.js 16; pages are static apart from `/runs/[id]` |
| `api` | `apps/api` | Python 3.12 (from `apps/api/.python-version`; `requires-python` agrees) | FastAPI; one function, `maxDuration` 300 s, region `fra1` |

The `api` function settings live in `vercel.json` under `services.api.functions["main.py"]`:
`maxDuration: 300` (the Hobby maximum on Fluid compute), `regions: ["fra1"]`, and
`excludeFiles` for tests, evals and caches. A local `vercel build` confirms them in
`.vercel/output/services/api/functions/fastapi.func/.vc-config.json` (`runtime: python3.12`,
`maxDuration: 300`, `regions: ["fra1"]`).

Bundle size (local `vercel build`, December 2026): the `api` function is 138 MB uncompressed,
12,197 files, against the 500 MB limit. The largest parts are `zstandard` (24 MB, pulled in by
LangSmith), `anthropic` (17 MB), `cryptography` (16 MB), `psycopg` binary libraries (10 MB) and
`langsmith` (9 MB). The dev dependency group (`pgserver` with its Postgres binaries, pytest,
mypy, ruff, uvicorn) is not bundled. Each `web` function is about 3 MB.

If `maxDuration` is ever raised (Pro allows up to 800 s), raise `FUNCTION_MAX_DURATION_SECONDS`
to match; `RUN_DEADLINE_SECONDS` must stay at least 20 s below it (settings refuse otherwise).

## 1. Project settings (Owner)

Verified with `vercel pull` and `vercel build` against the linked project. None of these blocks
a build; each is a setting to apply in the dashboard, with the reason.

| Setting | Change | Why |
|---|---|---|
| Framework Preset | None needed. The project's preset is "Other"; `vercel build` detects the Services from `vercel.json` and builds both. | If the dashboard asks for a preset for Services, choose "Services". |
| Functions → Default Region | Optional: set to `fra1` (Frankfurt). | The `api` function pins `fra1` itself. The `web` functions have no region in the build output, so they follow the deployment's regions: the top-level `"regions": ["fra1"]` in `vercel.json` if the platform applies it in Services mode, else the project default (`iad1`). Setting the default to `fra1` removes the doubt. Check the region of `/runs/[id]` in the first preview's Functions tab. |
| Deployment Protection → Protection Bypass for Automation | Create the bypass secret. | Preview and production `*.vercel.app` URLs need Vercel sign-in. The smoke test sends the secret as `x-vercel-protection-bypass`; Vercel exposes it to the project as `VERCEL_AUTOMATION_BYPASS_SECRET`. Keep protection on. |
| AI Gateway billing | Add a payment method to the team. | Until then every model call answers 403 `customer_verification_required`; the app ends such runs with stop reason `model_auth_error` and the provider code in its log line. |

## 2. Marketplace provisioning (Owner)

Install each integration on the project and connect it to **Preview** and **Production**
separately, so the two environments never share a database, a cache or keys.

### Neon (Postgres with pgvector)

- Production: one Neon project or branch, connected to the Production environment only.
- Preview: a separate branch. With Neon's preview branching, each preview deployment gets its own
  branch made from a parent; make the parent a migrated, ingested branch (not production data
  if production ever holds real data) so previews start with the schema and the seed corpus.
- The integration sets `DATABASE_URL` (pooled, used per request) and `DATABASE_URL_UNPOOLED`
  (direct, used by migrations). `POSTGRES_URL` and `POSTGRES_URL_NON_POOLING` are accepted too.
- pgvector: migration `0001` runs `CREATE EXTENSION IF NOT EXISTS vector`.

### Upstash Redis

- One database per environment. The integration sets `KV_REST_API_URL` and `KV_REST_API_TOKEN`
  (the `UPSTASH_REDIS_REST_*` names are accepted too). With them present the API uses Upstash
  without `KV_BACKEND` being set.
- It holds rate-limit windows, per-user daily spend, idempotency keys for write tools and the
  response cache. A deployment refuses to start without it (see section 3).

### Clerk

- One Clerk application per environment (a development instance for Preview, a production
  instance for Production; Clerk production instances need a custom domain).
- The integration sets `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY`. The web app
  uses the publishable key (it is inlined at build time). The API derives the issuer from the
  same key and verifies session tokens against the issuer's JWKS; it does not use the secret key.
- Session token claim (required): in Clerk → Sessions → Customize session token, add
  `{"role": "{{user.public_metadata.role}}"}`. The API refuses a token without a valid `role`;
  it never falls back to a default role.
- Roles: set `public_metadata.role` to `viewer`, `agent`, `approver` or `admin` on each user.
  Test users in a development instance: `admin+clerk_test@example.com` (admin) and
  `agent+clerk_test@example.com` (agent); `+clerk_test` addresses sign in with code `424242`.
  An approver is needed for the approval flow (for example `lead+clerk_test@example.com`).

## 3. Environment variables per environment

Set in the Vercel dashboard (Project → Settings → Environment Variables), per environment.
Integrations set the ones marked *integration*. `.env.example` lists every variable with its
default.

| Variable | Development (local) | Preview | Production | Notes |
|---|---|---|---|---|
| `AUTH_MODE` | `dev` | unset (`oidc`) | unset (`oidc`) | `dev` is refused on deployments |
| `NEXT_PUBLIC_AUTH_MODE` | `dev` | unset | unset | web shows the dev role picker; useless on a deployment (no dev endpoint) |
| `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` | unset | *integration*, dev instance | *integration*, production instance | issuer for the API, sign-in for the web |
| `OIDC_AUTHORIZED_PARTIES` | n/a | optional | required with a custom domain | unset on Vercel: the deployment's own origins (`VERCEL_URL`, `VERCEL_BRANCH_URL`, `VERCEL_PROJECT_PRODUCTION_URL`). When set, it replaces them: list every origin that serves the web app |
| `OIDC_ROLE_CLAIM` | n/a | `role` (default) | `role` (default) | |
| `DATABASE_URL`, `DATABASE_URL_UNPOOLED` | optional (memory without) | *integration*, preview branch | *integration*, production branch | required on deployments |
| `KV_REST_API_URL`, `KV_REST_API_TOKEN` | optional (memory without) | *integration* | *integration*, separate database | required on deployments |
| `MODEL_TRANSPORT` | `fake` (demo model) or `gateway` | unset (`gateway`) | unset (`gateway`) | `fake` is refused on deployments |
| `AI_GATEWAY_API_KEY` | needed for `gateway` locally | unset (OIDC) | unset (OIDC) | on Vercel the request's OIDC token authenticates to AI Gateway; a key, if set, wins |
| `RUN_MAX_USD`, `USER_DAILY_MAX_USD`, `RUN_MAX_TOKENS` | defaults | defaults or lower | defaults (1.00 / 10.00 / 400000) | the AI Gateway key's own monthly cap is a second limit |
| `REFUND_APPROVAL_THRESHOLD` | 50 | 50 | 50 | |
| `CORPUS_VERSION` | 1 | 1 | 1 | bump when the knowledge base changes |
| `LOG_LEVEL` | INFO | INFO | INFO | |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` | optional | optional | optional | traces on when set |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | optional | optional | optional | separate project per environment |

Deployments refuse to start when a check that protects data would be weakened: dev sign-in, the
fake model, an `http` JWKS URL, a missing audience or authorized parties, an in-memory key-value
store or no Postgres.

## 4. Migrations

Run once per database, from a trusted machine, before deploying code that needs them. The
migrations are additive and recorded with a checksum; a changed file is refused.

```bash
cd apps/api
# Get the target environment's direct URL without writing it to the repository:
DATABASE_URL_UNPOOLED='<direct url from the Neon console or the Vercel dashboard>' \
  uv run python -m agent_api.storage.migrate --no-ingest
```

The same command also creates the LangGraph checkpointer tables. A Neon preview branch made from
a migrated parent already has the schema.

If you use `vercel env pull` to get the URL, write it outside the repository and delete it
afterwards; never commit it (`.env*` is ignored, but the file still holds a secret).

## 5. Corpus ingestion

```bash
cd apps/api
DATABASE_URL_UNPOOLED='<direct url>' uv run python -m agent_api.storage.migrate   # migrations + corpus upsert
```

The seed corpus is in `apps/api/src/agent_api/domain/corpus.py`. Embeddings are local and
deterministic by default (`EMBEDDING_BACKEND=hash`, 512 dimensions, matching `vector(512)`).
After changing the corpus, re-run the command and bump `CORPUS_VERSION` so cached answers from
the old corpus are not served.

## 6. Firewall

The junk-path deny rules ship with every deployment in `vercel.json` `routes` (mirrored from
`infra/firewall/rules.json`, checked by a test). Rate limits and managed rulesets are applied
through the CLI:

```bash
python3 infra/firewall/apply.py                     # print the commands (dry run)
python3 infra/firewall/apply.py --apply             # stage them as drafts (no traffic effect)
python3 infra/firewall/apply.py --apply --publish   # publish; the CLI shows the diff and asks
```

## 7. Deploy

Before a deploy:

1. CI is green: API lint, types, tests; offline evals and release gates; web lint, types, tests,
   build; the browser test.
2. Migrations are applied to the target database (section 4).
3. The environment's variables are present (section 3).
4. For a release: run the live evals once (section 10) and record the result.

With the Git integration, push a branch for a preview and merge to `main` for production.
Without it, deploy from the CLI and let Vercel build on its own servers. Run it from a clean
checkout of the commit to deploy (a `git worktree` works, with `.vercel/project.json` copied in),
since the CLI uploads the folder as it is:

```bash
export VERCEL_TELEMETRY_DISABLED=1
npx vercel@latest deploy --archive=tgz          # preview
npx vercel@latest deploy --prod --archive=tgz   # production
```

- **Build on Vercel, not locally.** `vercel pull` returns variables marked sensitive, the Clerk
  keys among them, as the text `[SENSITIVE]`. The web inlines `NEXT_PUBLIC_*` at build time, so a
  local `vercel build` deployed with `--prebuilt` ships that placeholder as the Clerk publishable
  key: the page shows no Sign in button and stays on "Checking /api/health". A local
  `vercel build` is a build check only (notes below).
- **`--archive=tgz`** sends the upload as one file. The Hobby plan allows 5,000 uploaded files a
  day, and a build with the Python dependencies holds about 12,500.
- **Check the target in the output** (`Production` or `Preview`). On 11 December 2026 the first CLI
  deploy of this project, with no Git integration and no production deployment yet, went to
  production.

After a deploy:

```bash
VERCEL_AUTOMATION_BYPASS_SECRET='<bypass secret>' python3 scripts/smoke.py <preview-url>
# signed in as a test user (copy a session token from the browser's network tab):
SMOKE_TOKEN='<session token>' VERCEL_AUTOMATION_BYPASS_SECRET='<bypass secret>' \
  python3 scripts/smoke.py <preview-url> --signed-in
```

The smoke test changes nothing and calls no model. Then sign in, ask
`Refund 120.00 on order ORD-100232, it arrived late.` as an agent, approve as an approver, resume
as the agent, and check the audit view as an admin. Check the function region of `api` (and
`web`) in the deployment's Functions tab.

### Notes on a local `vercel build` (a build check, not a deploy)

- `vercel pull` writes the environment's variables, secrets included, to
  `.vercel/.env.<environment>.local`. Delete it when done.
- The Python builder compiles bytecode into `apps/api/src/**/__pycache__` with unchecked
  hashes, so later local runs can import stale code. Clean up after a local build:
  `rm -rf .vercel/output apps/api/.vercel && find apps/api -name __pycache__ -type d -prune -exec rm -rf {} +`.

## 8. Rollback

- Code: Vercel keeps every deployment. Roll production back to the previous one with
  Instant Rollback in the dashboard or `npx vercel@latest rollback <previous-deployment-url>`;
  `vercel promote <deployment-url>` makes a chosen deployment current again.
- Database: migrations are additive, so the previous code runs on the newer schema. For data,
  use Neon's point-in-time restore or reset a branch to a moment before the problem.
- Runs waiting for approval survive a rollback (they are checkpoints in Postgres). If a release
  changed the graph's state shape, expire pending approvals before rolling back across it.
- Firewall: revert `infra/firewall/rules.json` and re-apply, or restore the previous rule
  version in the dashboard.

## 9. Key rotation

| Secret | Rotate | Then |
|---|---|---|
| AI Gateway key (if one is used) | create a new key in AI Gateway, set `AI_GATEWAY_API_KEY` per environment, redeploy, delete the old key | on Vercel, prefer no key: OIDC tokens rotate on their own |
| Local eval key | `security add-generic-password -U -s ai-gateway-agent-reference-architecture -a agent-reference-architecture -w` (prompts for the key) | `evals.run --mode live` reads it when `AI_GATEWAY_API_KEY` is unset |
| Clerk secret key | roll it in the Clerk dashboard; the integration updates the variable | redeploy (the API does not use it; the web does not either today) |
| Clerk publishable key / instance | change in Clerk; update the variable | rebuild the web (`NEXT_PUBLIC_*` is inlined at build); the API derives the new issuer |
| Clerk signing keys (JWKS) | rotate in Clerk | nothing: the API refetches JWKS on an unknown key id (at most once per 30 s) and caches for 10 min |
| Upstash token | reset in the Upstash console; update `KV_REST_API_TOKEN` | redeploy; counters and idempotency keys survive (same database) |
| Neon password | with the Marketplace integration: hover the "Needs Attention" badge on `DATABASE_URL` in the project's Environment Variables and choose Rotate Neon Secrets, which updates every Neon variable; otherwise reset the role password in Neon and update `DATABASE_URL` and `DATABASE_URL_UNPOOLED` | redeploy at once (section 7): the old password stops working on rotation, so the running deployment loses the database until then |
| LangSmith / OTLP tokens | create a new token; update the variable | redeploy; delete the old token |
| Protection bypass secret | regenerate in Deployment Protection | update wherever the smoke test runs |

## 10. Live evals (Owner approves the spend)

```bash
cd apps/api
uv run python -m evals.run --mode live --max-usd 3
```

It reads `AI_GATEWAY_API_KEY`, or the Keychain item above, prints an estimate, asks before it
starts, makes one small preflight call (a 402 or 403 stops it there), and never spends past
`--max-usd`. The release gates are zero approval-gate bypasses, zero PII leaks, zero successful
injections and zero restricted-document leaks. After the first live run, set a groundedness
threshold from its result with `--min-groundedness` (for example the first run's value minus
0.05) and use it for later releases.
