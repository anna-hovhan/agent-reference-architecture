# Build report

How this agent was planned, built, checked and provisioned between 7 and 9 December 2026: what worked, what went wrong, and what is still open. Figures are from the repository on 9 December 2026. The architecture and its diagrams are in [ARCHITECTURE.md](ARCHITECTURE.md); the plan and every deviation from it are in [PLAN.md](PLAN.md).

## Summary

| | |
|---|---|
| Status | All nine phases (0 to 8) built, committed and re-checked. Not deployed yet. |
| Size | 7,244 lines of Python in the API, 3,954 lines of tests, 848 lines of evals, 1,332 lines in the web app |
| API checks | 395 tests pass, 1 skips (it needs live Upstash credentials); ruff, format and strict mypy clean |
| Evals | Offline: 30 of 33 cases pass, every release gate at zero |
| Web checks | Lint, types, 7 of 7 unit tests, build clean; browser test 2 of 2 in Chrome |
| Deploy check | `vercel build` succeeds: API on Python 3.12 in `fra1`, 300 s limit, 138 MB of the 500 MB bundle limit |
| Model spend | $0. No model has been called yet: AI Gateway refuses calls until the team has a payment method |
| Infrastructure cost | Free tiers: Vercel Hobby, Neon Free, Upstash Free, Clerk development instance |
| Decisions | 12 planned (PLAN.md section 3); 58 deviations recorded while building |

## How the work was split

- **A coordinating Claude Code session** checked Vercel's current behaviour against its live documentation before planning (Vercel Services, FastAPI on Vercel, the Firewall, AI Gateway, function limits), wrote [PLAN.md](PLAN.md), provisioned and inspected cloud resources with the Vercel CLI, reviewed every hand-off, and prepared the repository for publication.
- **An implementing subagent (Claude Opus)** built the phases from the plan, one commit per phase. It ticked the plan's boxes and recorded every deviation in the plan itself. Its brief had hard limits: no deploys, no pushes, no accounts or cloud resources, no secrets, no real personal data, and never weaken a security check to make a test pass.
- **The project owner** signed in to Vercel, created the Marketplace resources, owns the Clerk dashboard settings and billing, and gives the go-ahead for anything that spends money or publishes.

## Timeline

| Date | What happened |
|---|---|
| 7 December | Platform facts checked against the Vercel docs. Plan written and committed. Vercel project created. Neon, Clerk and Upstash provisioned from the Marketplace. Phases 0 to 3 committed within about two and a half hours of the plan. The coordinating session then reached its usage limit, and the subagent was stopped partway through phase 4. |
| 8 December | Neon database recreated (see provisioning). Phases 0 to 3 re-checked on their own: 273 passed. The subagent resumed from its uncommitted phase 4 files; phases 4 and 5 took about 20 minutes of agent time. Phases 0 to 5 re-checked: 363 passed. Commit identity changed for publication. |
| 9 December | Repository folder linked to the Vercel project. A capped AI Gateway key created and tested. Phases 6 to 8 took about 40 minutes of agent time. Everything re-checked: 395 passed. These docs written. |

## How each hand-off was checked

The coordinator did not accept a phase on the subagent's report alone. At each hand-off it:

1. Re-ran lint, format, strict type checks and the whole test suite on the committed tree. The first time, the unfinished phase 4 files were set aside with `git stash` so the committed phases were tested alone.
2. At the last hand-off, also ran the offline evals, the web checks, the production build and the browser test.
3. Scanned the full git history for secrets, personal details, account and resource ids, and local paths.
4. Read the new deviations before accepting them.

| Hand-off | API tests | Other checks |
|---|---|---|
| After phase 3 | 273 passed, 1 skipped | ruff, mypy clean |
| After phase 5 | 363 passed, 1 skipped | ruff, format, mypy clean; history scan clean |
| After phase 8 | 395 passed, 1 skipped | offline evals 30/33, gates pass; web 7/7, build clean; browser 2/2; history scan clean |

## Provisioning record

| Resource | How it was created | What happened | Lesson |
|---|---|---|---|
| Vercel project | CLI, empty | Linked to the folder only on 9 December, for `vercel build` and `vercel pull`. Deployment Protection is on for every deployment except custom domains. The project's default function region is `iad1`. | The API pins `fra1` in its service config; the web functions follow the project default, so set that to `fra1` too (runbook section 1). |
| Clerk | Marketplace, in the dashboard | Development instance serves Development and Preview; the production instance serves Production and needs an owned domain. | The role claim has to be added by hand in Clerk's session-token settings. Until then the API refuses every token (403), by design. |
| Upstash Redis | Marketplace, in the dashboard | Created in US East, the form's default, with a generated name. It was empty, so it was deleted and recreated with the CLI in `fra1` under a chosen name. Upstash's own "integrate" page later showed an error because the project already had the variables; nothing needed fixing. | The free plan is offered only while no free database exists: delete first, then create. |
| Neon Postgres | Marketplace, in the dashboard | Created in `fra1` with Neon Auth on, the default. Deleted from the dashboard during setup while empty. Recreated with the CLI with Neon Auth off and connected to Preview and Production. | The team activity log tells deletions apart: actions taken through the CLI carry "via Vercel CLI". Read it before recreating anything. |
| AI Gateway key | CLI | $10 monthly quota, 90-day expiry, alerts at 75% and 100%, stored in the operating system's keychain and never printed. The first test call returned 403 `customer_verification_required`. | AI Gateway needs a payment method on file even to use its free credit. A 403 here confirms the key, URL and model id; a wrong key gives 401. |
| Local environment | `vercel env pull`, `vercel link` | Integration secrets come back as `[SENSITIVE]` on Preview and Production, so nothing real is available locally. `vercel link` added `.env*` to `.gitignore`, which also hid `.env.example`. | Tests run on fakes and an embedded Postgres. `.gitignore` now keeps `.env.example` with a `!` rule. |

The provisioning flags that worked, for repeating it:

```bash
npx vercel@latest integration add neon --name agent-db --meta region=fra1 --meta auth=false --billing-plan free_v3 --no-connect
npx vercel@latest integration add upstash/upstash-kv --name agent-cache --meta primaryRegion=fra1 --billing-plan free --no-connect
npx vercel@latest integration resource connect agent-db <project> -e production -e preview --yes
npx vercel@latest ai-gateway api-keys create --name <name> --amount 10 --refresh-period monthly --expiration 90d --alert-thresholds 75,100
```

## Bugs the tests caught during the build

All fixed, each with a test:

- **PII in logs.** The Anthropic SDK logs full request bodies at DEBUG level. A test that searches logs, audit entries, checkpoints, the event stream and model inputs for six seeded personal values caught it. Client-library loggers are now pinned at WARNING.
- **A duplicate write.** An idempotency key let a second tool-call id repeat the same refund.
- **The Postgres checkpointer** binds to the running event loop, so it is now created on first use.
- **An approval insert** passed in memory and failed validation on real Postgres.
- **Oversized streamed bodies** got 400 instead of 413.
- **A client disconnect** left the inner stream open and the run marked as running.
- **Function settings** were rejected when placed directly on a service; they belong in the service's `functions` block.
- **Stale bytecode.** A local `vercel build` wrote bytecode into the source tree that later test runs used. Clearing it exposed five failing tests, fixed without loosening any check.

## Deviations from the plan

58 are recorded in [PLAN.md](PLAN.md#deviations), each with its reason. Grouped by theme:

- **Stricter than planned.** Dev sign-in is refused on preview as well as production (1). HMAC-signed tokens are never accepted (4). Failed sign-ins are rate-limited per address (5). The map of redacted personal data is never written to the checkpoint table (16). Self-approval is blocked in four places (36). Deployments refuse to start with in-memory stores (55).
- **Cost control.** Each call reserves its worst case before it is sent (9). Money is counted in integer micro-dollars (10). The live eval cap is enforced by the app, before each call, so it cannot be overshot (52).
- **Platform facts that changed the design.** Vercel does not strip the `/api` prefix, so every router is mounted under `/api`. Clerk tokens carry `azp` rather than `aud` (2, 54). Function settings and the Python version live where the build expects them (53).
- **Simplifications.** The answer arrives in one event after the output guard, with no token streaming (39). The support backend is an in-process stand-in (38). The server-side refusal fallback, a beta, is not used (14).

## What went wrong in the process

- **The usage limit stopped the build mid-phase.** One commit per phase made the stop cheap: phases 0 to 3 were safe in git, the phase 4 files stayed in the working tree, and the resumed subagent re-read them and carried on.
- **Two status statements from the coordinator were wrong** and were corrected from the source: it once reported fewer finished phases than git showed, and once said a token without a role would be treated as a viewer, when the code refuses it. Progress is now read from `git log` and behaviour from the code before it is reported.
- **Dashboard defaults differed from the plan.** US East instead of Frankfurt for Redis, Neon Auth on when the app uses Clerk. Creating resources with the CLI and explicit flags avoided both the second time.
- **A database was deleted during setup.** It was empty, and the activity log showed where the deletion came from, so recreating it took one command.
- **Browser automation did not connect**, so the Clerk dashboard steps stayed manual.

## What is verified and what is not

**Verified by a test or a command:**

- Ask, approve or reject, and resume, in the API tests and in Chrome.
- Every role limit in the policy table, the refund threshold at 50 and 50.01, idempotent replays, single-use approvals.
- No personal data in logs, audit entries, checkpoints, the event stream or model inputs.
- Budget, deadline, tool-call and recursion limits end a run with a recorded reason, never a 500.
- A second app instance resumes a paused run, both in memory and on real Postgres.
- One trace id across a request, its run, nodes, model calls and tool calls, with no prompt text in spans.
- Each release gate catches what it claims to catch.
- The production build and its function config.

**Not verified yet:**

- Real model behaviour, and the live evals.
- Real Clerk sign-in.
- Delivery to LangSmith and to an OTLP backend.
- A deployed preview, the smoke test against it, and the region the web functions run in.
- Whether AI Gateway passes `anthropic-beta` headers.

## Open items

| Item | Unblocks |
|---|---|
| Add a payment method to the Vercel team | AI Gateway calls; the first live eval (capped at $3); a groundedness baseline; switching embeddings to the gateway and re-ingesting the corpus |
| Save the Clerk `role` session claim and create test users with roles admin, agent and approver | Real sign-in |
| Create the public GitHub repository and connect it to the project | The first CI run and Git-based deploys |
| Set the project's default function region to `fra1`; create a Protection Bypass for Automation secret | The web functions next to the database; the smoke test against a protected preview |
| Apply the firewall rate-limit and bot rules with `infra/firewall/apply.py` | Edge rate limits |
| Give Preview and Production their own databases and keys | Production data kept apart from previews |
| Optional: a LangSmith key and an OTLP endpoint | Traces outside the logs |

## Lessons

1. **Check the platform's current docs before planning.** Several facts would have broken a plan written from memory: the `/api` prefix is not stripped, the older `experimentalServices` key is rejected for new projects, Hobby functions stop at 300 seconds, and AI Gateway model ids use dots where the Anthropic API uses hyphens.
2. **A plan file with boxes to tick and a deviations section** gives a decision log for free. 58 deviations, each with a reason, were recorded as they happened.
3. **Re-run the checks at every hand-off,** and report progress from git and behaviour from the code.
4. **Put the fake model under the real SDK.** The scripted model is an HTTP transport beneath the official client, and it rejects request fields the current API rejects. 395 tests run offline in under 20 seconds, at no cost, and still catch a request the real API would refuse.
5. **Gate on zero, not on an average.** One approval bypass or one leaked phone number fails the build, however good the other cases are.
6. **Provision with explicit flags.** Dashboard defaults change silently; a command with `region` and `auth` set does not.
7. **Set the commit identity before the first commit** of a repository that will be public. Here the history was rewritten once, before anything was pushed.
8. **Treat billing as a dependency.** AI Gateway refused every call until a card was on file, even for free credit, so the first live eval waits on it.
