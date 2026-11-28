# HabitLoop

A multi-tenant platform where people track habits, join public or private challenges, and connect
wearable / partner integrations. Built as a learning and case-study project (NAGP Case Study 3:
*Community Challenge and Partner Integration Platform*).

> **Status: all six backend services implemented locally: User (3A), Activity (3B), Challenge (3C), Integration (3D), Analytics (3E) and Recommendation (3F).**
> Implemented: the **User Service** (registration by creating a tenant or redeeming a single-use
> invitation, login, JWT authentication, tenant info, administrator-only invitations) backed by
> PostgreSQL with forced row-level security, plus reusable authentication/tenancy plumbing for the
> other services. The **Activity Service** adds habits, immutable schedule versions, scheduled
> occurrences, manual logging with idempotency and late corrections, and lifecycle events in an outbox
> (see [docs/ACTIVITY_SERVICE.md](docs/ACTIVITY_SERVICE.md)). The **Challenge Service** adds communities, public and
> private challenges, invitations, a versioned progress ledger and a leaderboard, fed by Activity events through a
> **local** outbox relay (see [docs/CHALLENGE_SERVICE.md](docs/CHALLENGE_SERVICE.md)). The **Integration Service** adds partner
> connections, HMAC-authenticated wearable-event ingestion (with a synthetic simulator), the Lambda normalisation handler and an EventBridge adapter (application code only), see
> [docs/INTEGRATION_SERVICE.md](docs/INTEGRATION_SERVICE.md). The **Analytics Service** adds idempotent event consumption into a rebuildable DynamoDB projection and read-only
> analytics APIs (completion rate, weighted consistency, streaks, 8-week trend, tenant cohort, challenge progress and the Recommendation data contract), see
> [docs/ANALYTICS_SERVICE.md](docs/ANALYTICS_SERVICE.md). The **Recommendation Service** adds deterministic, explainable schedule recommendations (rules R1-R3) with a recoverable,
> idempotent acceptance through Activity, see [docs/RECOMMENDATION_SERVICE.md](docs/RECOMMENDATION_SERVICE.md); the frontend contract is in
> [docs/FRONTEND_HANDOFF.md](docs/FRONTEND_HANDOFF.md). The **SvelteKit frontend (Phase 4)** is a functional same-origin backend-for-frontend with all
> product screens, four Lit components, genuine form actions and rune-based state, see [docs/FRONTEND.md](docs/FRONTEND.md) and
> [docs/DEMO_SCENARIO.md](docs/DEMO_SCENARIO.md); it is verified by unit tests and cookie-aware HTTP tests against the running native stack, **not** by a real browser
> (Playwright specs are written but unexecuted). Docker/Compose files (now including the event pipeline, scheduler and emulator init) and a manual-only GitHub Actions workflow draft exist but have **not yet been built or run**. See
> [docs/USER_SERVICE.md](docs/USER_SERVICE.md) and [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

## Architecture in brief

| Service | Port | Responsibility |
|---|---|---|
| `user` | 8001 | authentication, tenants, invitations (implemented - see docs/USER_SERVICE.md) |
| `activity` | 8002 | habits, schedules, occurrences, manual logging (implemented - see docs/ACTIVITY_SERVICE.md) |
| `challenge` | 8003 | communities, challenges, invitations, progress ledger (implemented - see docs/CHALLENGE_SERVICE.md) |
| `integration` | 8004 | partner connections, wearable event ingestion, normalisation (implemented - see docs/INTEGRATION_SERVICE.md) |
| `analytics` | 8005 | completion trends, cohort insights, streaks (DynamoDB projection; implemented - see docs/ANALYTICS_SERVICE.md) |
| `recommendation` | 8006 | frequency and timing optimisation (implemented - see docs/RECOMMENDATION_SERVICE.md) |

- **Backend:** Python 3.14, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL (one database, one schema and
  one role per service).
- **Frontend:** SvelteKit (Svelte 5 runes, TypeScript) with Lit web components. Built with
  `adapter-node`: static output (`build/client`, `build/prerendered`) is designed to be hosted from
  object storage behind a CDN while the Node server runtime executes genuine form actions.
- **Planned (not implemented):** transactional outbox, event-driven processing pipeline, DynamoDB
  analytics projection, AWS deployment. Nothing in this repository deploys to or calls AWS; local
  mode refuses to start if real AWS credentials or endpoints are configured.

## Repository layout

```
libs/habitloop_common/   shared plumbing only: settings, logging, errors, health, DB/migration helpers
services/<service>/      one FastAPI app per service (own pyproject, Dockerfile, Alembic, tests)
frontend/                SvelteKit app, Lit components, Vitest tests, form-action verification
infra/db/bootstrap.sql   idempotent roles / schemas / privileges
infra/terraform/         (placeholder - infrastructure arrives in a later phase)
lambdas/                 (placeholder - event handlers arrive with the event pipeline)
simulator/               (placeholder - partner simulator)
local/compose/           preliminary Docker Compose stack (UNVALIDATED)
local/gateway/           nginx path-routing stand-in for the load balancer (UNVALIDATED)
scripts/dev/             PowerShell/Python helpers for native development
tests/                   cross-cutting tests (guard, script consistency, database, compose static)
docs/                    VERSIONS, LOCAL_DEVELOPMENT, KNOWN_LIMITATIONS
```

## Quick start (native, Windows / PowerShell)

Prerequisites: Python 3.14, [uv](https://docs.astral.sh/uv/), Node.js 24 + npm, and a portable
PostgreSQL 17 (see [docs/LOCAL_DEVELOPMENT.md](docs/LOCAL_DEVELOPMENT.md) for the verified download).

```powershell
uv sync --all-packages                       # Python deps (venv kept outside the repo, see docs)
.\scripts\dev\frontend.ps1 install           # npm ci (node_modules kept outside the repo)
.\scripts\dev\pg.ps1 init                    # portable PostgreSQL: initdb, roles, schemas, start
.\scripts\dev\migrate.ps1                    # baseline migrations for the five DB-backed services
.\scripts\dev\emulators.ps1 start            # moto (local AWS emulation) on 127.0.0.1
.\scripts\dev\services.ps1 start             # six services on 127.0.0.1:8001-8006
.\scripts\dev\frontend.ps1 build; .\scripts\dev\frontend.ps1 start   # http://127.0.0.1:3000
.\scripts\dev\health.ps1                     # liveness/readiness table
```

Stop everything with `frontend.ps1 stop`, `services.ps1 stop`, `emulators.ps1 stop`, `pg.ps1 stop`.

## Quick start (Docker Compose, Linux / macOS / CI)

Needs Docker with the Compose plugin and `openssl`. Everything is synthetic and local: no real AWS credential is used, and every cloud client points at the bundled emulator.

```bash
# 1. throwaway secrets (never commit them); see scripts/ci/gen_ci_secrets.sh for the full list of variables
export POSTGRES_PASSWORD=... HL_PW_MIGRATOR=... HL_JWT_PRIVATE_KEY_PEM="$(cat private.pem)" ...
# 2. build and start (migrations and emulator setup run as one-shot jobs; services wait for health)
docker compose -f local/compose/docker-compose.yml up -d --build
bash scripts/ci/wait_ready.sh 300
# 3. open the application (use exactly this origin)
open http://127.0.0.1:3000
# 4. stop and remove only this project's containers and volumes
docker compose -f local/compose/docker-compose.yml down -v --remove-orphans
```

Details, ports and processing modes: [docs/DOCKER_COMPOSE.md](docs/DOCKER_COMPOSE.md). AWS deployment proposal (not deployed): [docs/AWS_DEPLOYMENT.md](docs/AWS_DEPLOYMENT.md). The stack was built and run on a GitHub-hosted runner; see [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) for what has and has not been verified.

## API documentation (OpenAPI)

Each service publishes its contract; the committed copies are in [docs/openapi](docs/openapi) (`user`, `activity`, `challenge`, `integration`, `analytics`, `recommendation`) and a test keeps them equal to the code. In local mode a running service can also serve interactive API docs. Event contracts are in `contracts/events`.

## User walkthrough

[docs/DEMO_SCENARIO.md](docs/DEMO_SCENARIO.md) is the step-by-step walkthrough: registration, activity, challenge, partner connection with a simulated wearable event, the live dashboard update, analytics and the personalised timing recommendation with its acceptance. `frontend/e2e/walkthrough.spec.ts` automates the same journey in a real browser.

## Browser and accessibility tests

```bash
cd frontend && npm ci && npx playwright install chromium && npx playwright test
```

The suite covers JavaScript-disabled form submissions, the four Lit components, desktop and mobile layouts, automated axe-core checks (WCAG 2.x A/AA rules; not a manual audit) and a hydration regression. Screenshots taken locally are not deployment evidence.

## Tests

```powershell
.\scripts\dev\test.ps1                 # unit/smoke, no database needed
.\scripts\dev\test.ps1 -Integration    # + migrations, role isolation (run-scoped disposable DB, dropped afterwards)
.\scripts\dev\test.ps1 -Lint           # ruff + mypy (strict)
.\scripts\dev\frontend.ps1 check|lint|test|verify
.\scripts\dev\stack.ps1 up -Native     # then frontend.ps1 native: HTTP suites on the disposable DB habitloop_native
.\scripts\dev\scan.ps1                 # secret / identifier hygiene scan before committing
```

## Security notes

No credentials are stored in this repository. Local credentials are generated into a directory
outside the working tree. `.gitignore` excludes environment files, keys, state files and runtimes.
