# HabitLoop

A multi-tenant platform where people track habits, join public or private challenges, and connect
wearable / partner integrations. Built as a learning and case-study project (NAGP Case Study 3:
*Community Challenge and Partner Integration Platform*).

> **Status: complete.** All six backend services, the SvelteKit frontend (Lit components, form actions), the Docker Compose stack, hosted-runner browser tests (21 of 21) and a temporary AWS deployment are implemented.
> The AWS deployment (Terraform, ECS Fargate, RDS, DynamoDB, EventBridge, SQS, Lambda) was validated over HTTPS at API level. **CloudFront is not part of it**: AWS requires account verification before CloudFront can be used, so the
> frontend is served from a Lambda Web Function regional HTTPS endpoint, which is **not a CDN**. See [docs/AWS_DEPLOYED_ARCHITECTURE.md](docs/AWS_DEPLOYED_ARCHITECTURE.md), [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md), [docs/AWS_DEPLOYMENT.md](docs/AWS_DEPLOYMENT.md)
> and [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md). Per-service guides: [User](docs/USER_SERVICE.md), [Activity](docs/ACTIVITY_SERVICE.md), [Challenge](docs/CHALLENGE_SERVICE.md),
> [Integration](docs/INTEGRATION_SERVICE.md), [Analytics](docs/ANALYTICS_SERVICE.md), [Recommendation](docs/RECOMMENDATION_SERVICE.md); frontend: [docs/FRONTEND.md](docs/FRONTEND.md); walkthrough: [docs/DEMO_SCENARIO.md](docs/DEMO_SCENARIO.md).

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
- **Event pipeline:** transactional outbox, EventBridge, a Python Lambda, SQS and an idempotent DynamoDB analytics projection. Locally everything runs against an emulator; cloud mode is an explicit opt-in (`HL_ALLOW_AWS_RUNTIME=1`) and local mode refuses real AWS credentials or endpoints.
- **Deployment:** `infra/terraform` (VPC, ECS Fargate, RDS with IAM authentication, ALB, DynamoDB, EventBridge, SQS, Lambda, ECR, CloudWatch).

## Repository layout

```
libs/habitloop_common/   shared plumbing only: settings, logging, errors, health, DB/migration helpers
services/<service>/      one FastAPI app per service (own pyproject, Dockerfile, Alembic, tests)
frontend/                SvelteKit app, Lit components, Vitest tests, form-action verification
infra/db/bootstrap.sql   idempotent roles / schemas / privileges
infra/terraform/         AWS infrastructure (Terraform); infra/builder: temporary image builder
lambdas/                 partner-event normalisation Lambda
simulator/               synthetic wearable / partner event simulator
local/compose/           Docker Compose stack (built and run on a hosted runner)
local/gateway/           nginx path-routing stand-in for the load balancer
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

Details, ports and processing modes: [docs/DOCKER_COMPOSE.md](docs/DOCKER_COMPOSE.md). AWS deployment: [docs/AWS_DEPLOYMENT.md](docs/AWS_DEPLOYMENT.md) and [docs/AWS_DEPLOYED_ARCHITECTURE.md](docs/AWS_DEPLOYED_ARCHITECTURE.md). The stack was built and run on a GitHub-hosted runner; see [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) for what has and has not been verified.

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

## What was verified, and where

| Level | What ran | Evidence |
|---|---|---|
| Local / native | unit (392), integration (953, disposable PostgreSQL), lint and type checks, native HTTP suites | `scripts/dev/test.ps1`, `docs/LOCAL_DEVELOPMENT.md` |
| Docker Compose + hosted browser | Compose stack built and run on a GitHub-hosted runner; 21 Playwright tests (including axe-core checks and the full walkthrough) against **Docker Compose** | `.github/workflows/compose-e2e.yml` (manual trigger only) |
| Cloud HTTP/API | 39 automated checks and a recommendation run against the **deployed AWS** application (`scripts/deploy/cloud_validate.py`); no browser involved | `docs/AWS_DEPLOYED_ARCHITECTURE.md` |
| Owner browser validation | registration, activities, wearable event, dashboard refresh, DONE/MISSED, challenges, analytics performed manually in a browser on the **deployed AWS** application | screenshots supplied with the submission (not part of this repository) |

The hosted-runner browser tests were **not** executed against the AWS deployment. Monitoring and alerting are described in [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md); the rendered network diagram is [docs/diagrams/habitloop-aws-network.png](docs/diagrams/habitloop-aws-network.png).

## Licence

MIT, see [LICENSE](LICENSE). Third-party notices: [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md).

## Security notes

No credentials are stored in this repository. Local credentials are generated into a directory
outside the working tree. `.gitignore` excludes environment files, keys, state files and runtimes.
