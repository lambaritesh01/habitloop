# Local development (native)

This describes the **native** workflow (no containers). Container validation is a separate,
still-pending step (see [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md)).

## Where things live

Runtimes and credentials are kept **outside** the repository, under
`%LOCALAPPDATA%\NAGP-AWS\habitloop\`:

| Path | Contents |
|---|---|
| `venv\` | Python virtual environment (`UV_PROJECT_ENVIRONMENT`) |
| `frontend-deps\` | the only place `npm` runs; `frontend\node_modules` is a junction to it |
| `pg\pgsql\` | portable PostgreSQL binaries (not a Windows service) |
| `pgdata\` | PostgreSQL data directory |
| `secrets\local.env` | generated local database passwords (never printed, never committed) |
| `run\`, `logs\` | pid files and service logs |

Why `npm` runs elsewhere: `npm install` deletes and recreates `node_modules`, which would replace the
junction with a real directory in the synced working tree.

## One-time setup

1. **Python deps:**
   `$env:UV_PROJECT_ENVIRONMENT="$env:LOCALAPPDATA\NAGP-AWS\habitloop\venv"; uv sync --all-packages --python <python 3.14>`
   Behind a TLS-inspecting proxy add `UV_SYSTEM_CERTS=1` (uses the Windows trust store; verification
   stays on).
2. **Frontend deps:** `.\scripts\dev\frontend.ps1 install` (uses `NODE_USE_SYSTEM_CA=1`; Playwright
   browser downloads are disabled).
3. **PostgreSQL 17 portable:** download the *Windows x86-64 binaries (zip)* from the PostgreSQL
   binaries page of EDB, verify the SHA-256 against EDB's published `.sha256` file, extract it to
   `%LOCALAPPDATA%\NAGP-AWS\habitloop\pg\` (so that `pg\pgsql\bin\postgres.exe` exists). Record the
   version and hash in `docs/VERSIONS.md`.
4. `.\scripts\dev\pg.ps1 init` - initialises the cluster (SCRAM auth, `127.0.0.1:54329` only),
   generates credentials into `secrets\local.env`, creates database `habitloop`, applies
   `infra/db/bootstrap.sql` (six roles, five schemas).
5. `.\scripts\dev\migrate.ps1` - applies each service's baseline Alembic migration (the version table
   lives in the service's own schema).

## Daily commands

| Task | Command |
|---|---|
| Start / stop PostgreSQL | `pg.ps1 start` / `pg.ps1 stop` (`pg.ps1 status`, `pg.ps1 psql`) |
| Start / stop emulators (moto :5000) | `emulators.ps1 start` / `stop` |
| Start / stop services (:8001-8006) | `services.ps1 start [-Only user]` / `stop` / `status` |
| Frontend | `frontend.ps1 dev` (:5173) or `build` then `start` (:3000), `stop` |
| Health table | `health.ps1` (exit 1 if any service is not ready) |
| Migrations | `migrate.ps1 [-Service user]` |
| Whole stack | `stack.ps1 up [-Native]` / `status` / `down [-StopDatabase] [-DropNative]` (moto, six services, event pipeline, scheduler, built frontend on :3000). `-Native` binds every component to the disposable database `habitloop_native` |
| Disposable databases | `testdb.ps1 create|drop|list|counts|prune` (names must match `habitloop_(test|native|clean)[_id]`; the demo database `habitloop` is refused) |
| Demo-database cleanup | `cleanup_test_data.ps1 -Since <ISO time> -AllowDemoDatabase [-Apply]` (dry run by default; only needed if synthetic tenants were deliberately created in the demonstration database; refuses `habitloop` without `-AllowDemoDatabase`, loopback and HL_ENV=local only) |
| Demo history | `seed_history.ps1` (synthetic 28-day history + cohort colleagues via the injected-clock mechanism; see docs/DEMO_SCENARIO.md) |
| Tests | `test.ps1`, `test.ps1 -Integration`, `test.ps1 -Lint`, `frontend.ps1 check|lint|test|verify|native` |
| Hygiene scan | `scan.ps1` |

All scripts bind to `127.0.0.1`, refuse to start on a port that another program holds, and only stop
processes recorded in their own pid files whose command line still matches.

## Local-only AWS safety

Services call a fail-closed guard at start-up. In local mode they refuse to start if any AWS profile,
session token or role variable is present, if `AWS_ACCESS_KEY_ID` is anything but the dummy value
`local`, or if an AWS endpoint variable points anywhere but a loopback/emulator host. The dev scripts
scrub the inherited environment before launching anything. No AWS credentials are needed or used.

## Tests

* `test.ps1` - unit and smoke tests: per-service health/readiness/error format/OpenAPI/guard tests,
  the guard itself, script-to-registry consistency, and **static** Compose checks.
* `test.ps1 -Integration` - additionally needs PostgreSQL running: migrations (idempotent), service-role
  schema confinement, and readiness against a real database / an in-process moto server.
  Since Phase 4 it also asserts that no runtime or worker role (nor PUBLIC) holds any privilege on a schema's `alembic_version` table: the shared Alembic runner revokes them after every upgrade (ADR-029).
* `frontend.ps1 check|lint|test` - `svelte-check`, ESLint + Prettier, Vitest (API client, rune state,
  Lit component, validation).
* `frontend.ps1 verify` - builds nothing; starts the *built* server and proves the form action runs
  server-side (requires `frontend.ps1 build` first).
* **Test isolation (Phase 5).** `test.ps1 -Integration` never touches the demonstration database `habitloop`: it creates a run-scoped `habitloop_test_<id>` (bootstrap + migrations), runs pytest against it under a bounded timeout (`-TimeoutMinutes`, default 45; only this run's own process tree is stopped) and drops it in a `finally` block. A crash that skips cleanup leaves an idle database that `testdb.ps1 prune` removes (dry run first; databases with a live connection are skipped, so another active run is never disturbed). The native HTTP suites run against `stack.ps1 up -Native` (database `habitloop_native`); their global setup refuses a stack bound to any other database. Drop it afterwards with `stack.ps1 down -DropNative`. Earlier phases left ~760 tenants and ~12 000 outbox rows in the single shared database, and one backend run then took over 40 minutes with failures that were never identified; the cause is correlated with that accumulation, not proven.
* `frontend.ps1 native` - the **native HTTP integration suite** (`frontend/tests/native`): real SvelteKit server + real services + real pipeline, cookie-aware form posts without JavaScript. Needs `frontend.ps1 build` and `stack.ps1 up`.
* Playwright specs exist in `frontend/e2e` (walkthrough, JavaScript-disabled forms, Lit components, browser security) and passed 21 of 21 on a GitHub-hosted runner against Docker Compose (not run on this machine).
* Activity Service: schedule maths unit tests (DST gaps and folds, 23/25-hour days, zone changes), then API,
  state-machine, idempotency, concurrency, event-contract and database-isolation tests against the real
  `svc_activity` role. A fake clock makes midnight and the 24-hour deadline deterministic.

## Docker Compose

`local/compose/docker-compose.yml` and the Dockerfiles were written without a container runtime on this machine and were validated on a GitHub-hosted runner (see [DOCKER_COMPOSE.md](DOCKER_COMPOSE.md)). Required variables (supply through an untracked env file or the
shell, never commit them): `POSTGRES_PASSWORD`, `HL_PW_MIGRATOR`, `HL_PW_SVC_USER`,
`HL_PW_SVC_ACTIVITY`, `HL_PW_SVC_CHALLENGE`, `HL_PW_SVC_INTEGRATION`, `HL_PW_SVC_RECOMMENDATION`.

## Configuration reference (no secrets - names and meaning only)

The native dev scripts set everything below for you; you only need this table when running a service
by hand or writing your own env file (keep any such file untracked; `.env*` is git-ignored).

| Variable | Used by | Meaning |
|---|---|---|
| `HL_ENV` | all services | `local` (default) or `test`. Anything else is refused; `aws` is not enabled yet. |
| `HL_LOG_LEVEL` | all services | `INFO` by default. |
| `HL_DB_URL` | the five database-backed services | SQLAlchemy URL for that service's own role, e.g. `postgresql+psycopg://svc_<service>:<password>@127.0.0.1:54329/habitloop`. Without it, readiness reports 503. |
| `HL_MIGRATOR_DB_URL` | Alembic only | URL for the `migrator` role. |
| `HL_DYNAMODB_ENDPOINT` | analytics | Local emulator endpoint, e.g. `http://127.0.0.1:5000`. Must be a loopback/emulator host. |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | emulator clients | Dummy value `local` only. Any other key, an AWS profile, a session token or a role variable makes the guard refuse to start. |
| `AWS_DEFAULT_REGION` | emulator clients | `us-east-1`. |
| `HL_SERVICE_URL_<SLUG>` | frontend (server side) | Backend base URL per service (defaults to `http://127.0.0.1:<port>`). |
| `HOST`, `PORT`, `ORIGIN` | built frontend (`node build`) | Bind address, port and the public origin (needed for SvelteKit's CSRF origin check). |
| `HL_SCAN_EXTRA` | `scan.ps1` | Optional path to an untracked file of extra regexes the hygiene scan must reject. |
| `HL_TEST_MIGRATOR_URL`, `HL_TEST_DB_URL_<SERVICE>` | integration tests | Injected by `test.ps1 -Integration` from the generated local credentials. |

Local credentials are generated by `pg.ps1 init` into
`%LOCALAPPDATA%\NAGP-AWS\habitloop\secrets\local.env` (one random password per database role). That
file is outside the repository, is never printed by any script, and must never be copied into it.


## User Service workflow (Phase 3A)

Signing keys: `scripts/dev/gen_jwt_keys.py` (called by `services.ps1 start`) creates an ES256 key pair
in the same secrets directory, outside the repository; it never prints key material and will not
overwrite existing keys without `--force`. The User Service receives the private key
(`HL_JWT_PRIVATE_KEY_FILE`, or `HL_JWT_PRIVATE_KEY_PEM` when injected from a secret store); every
service can verify tokens with `HL_JWT_PUBLIC_KEY_FILE` / `HL_JWT_PUBLIC_KEY_PEM`. Without a usable
signing key the User Service reports not-ready and refuses authentication requests (503).

```powershell
.\scripts\dev\pg.ps1 init            # once; re-run is safe and tightens grants
.\scripts\dev\migrate.ps1            # users schema: 0001 baseline -> 0002 user schema
.\scripts\dev\services.ps1 start -Only user
.\scripts\dev\demo.ps1 all           # seed 2 synthetic tenants + walk the flow (credentials stay local)
.\scripts\dev\services.ps1 stop
```

`demo.ps1 seed` creates "Acme Wellness" (an administrator and an invited member), "Globex Fitness"
(one administrator) and a pending invitation, using only `@example.test` addresses. The generated
passwords and the invitation token are written to `secrets\demo-users.json` /
`secrets\demo-invitations.json` in the runtime directory and never printed.

Additional variables: `HL_JWT_PRIVATE_KEY_FILE|_PEM`, `HL_JWT_PUBLIC_KEY_FILE|_PEM`, `HL_JWT_ISSUER`
(default `habitloop-user`), `HL_JWT_AUDIENCE` (default `habitloop-api`), `HL_ACCESS_TOKEN_TTL_SECONDS`
(900), `HL_ARGON2_TIME_COST` / `HL_ARGON2_MEMORY_COST_KIB` / `HL_ARGON2_PARALLELISM` (3 / 65536 / 4;
the test suite lowers them for speed). Compose additionally needs `HL_JWT_PRIVATE_KEY_PEM`.

Tests that need the database (`test.ps1 -Integration`) also receive a superuser URL, the `psql` path
and the local credentials file so one test can build and drop a throw-away database to prove the
bootstrap and migrations work from scratch. Regenerate the committed API contract after changing
routes or schemas: `python scripts/dev/export_openapi.py` (a test compares it with the code).
See [USER_SERVICE.md](USER_SERVICE.md) for the API, database and security design.

## Challenge Service and event pipeline workflow (Phase 3C)

`pg.ps1 init` also creates three background-job roles (`svc_relay`, `svc_scheduler`, `svc_challenge_worker`, `svc_integration_worker`, `svc_analytics_operator`; passwords are generated into the
local credentials file on first run, never printed). The Challenge Service needs the public key, `HL_ACTIVITY_URL` and `HL_USER_URL`
(`services.ps1` sets them to the local ports). The relay uses `HL_RELAY_DB_URL`, the worker `HL_WORKER_DB_URL`, the maintenance job
`HL_SCHEDULER_DB_URL`.

```powershell
.\scripts\dev\migrate.ps1                         # challenge 0002, activity 0003
.\scripts\dev\services.ps1 start -Only user       # then activity, then challenge
.\scripts\dev\demo.ps1 seed
.\scripts\dev\demo.ps1 challenge                  # 17 checks incl. real relay/worker processes
.\scripts\dev\events.ps1 once|start|stop|status    # relay + worker
.\scripts\dev\services.ps1 stop
```

See [CHALLENGE_SERVICE.md](CHALLENGE_SERVICE.md). Note: `services.ps1 start` keeps the child process's output handles; run it with its
output redirected to a file when calling it from a tool that waits for the pipe to close.

## Integration Service, simulator and full event pipeline (Phase 3D)

`services.ps1 start -Only integration` also generates the partner-signing master key once (`gen_partner_key.py`, outside the repository, never printed)
and passes `HL_PARTNER_MASTER_KEY_FILE`, `HL_ACTIVITY_URL` and the public JWT key. The Integration relay and Lambda handler use `HL_RELAY_DB_URL` and
`HL_INTEGRATION_WORKER_DB_URL`; the Challenge relay writes `HL_CHALLENGE_EVENTS_FILE`. `events.ps1 once|start|stop|status` now runs four stages
(integration-relay, relay, worker, challenge-relay). `test.ps1 -Select <paths or -k expr>` runs a subset; `migrate.ps1 -Service <s> -Downgrade <rev>`
is for development only.

```powershell
.\scripts\dev\demo.ps1 integration            # 22 checks (needs user, activity, challenge, integration running)
$env:HL_SIM_KEY_ID = '<connection id>'; $env:HL_SIM_SECRET = '<secret shown once>'; .\scripts\dev\simulator.ps1 valid
```

See [INTEGRATION_SERVICE.md](INTEGRATION_SERVICE.md). Compose now also needs `HL_PARTNER_MASTER_KEY` and `HL_JWT_PUBLIC_KEY_PEM` for the integration container (static only).

## Analytics Service, DynamoDB projection and rebuild (Phase 3E)

`emulators.ps1 start` runs moto (DynamoDB + SQS) on 127.0.0.1:5000; `analytics.ps1 init` creates the local table and queues. While the emulator runs, `events.ps1` also starts the analytics
consumer and the Activity and Challenge relays fan out to the analytics queue (without the emulator the earlier pipeline behaves exactly as before). Variables (names only):
`HL_DYNAMODB_ENDPOINT`, `HL_DYNAMODB_TABLE`, `HL_SQS_ENDPOINT`, `HL_ANALYTICS_QUEUE_URL`, `HL_ANALYTICS_DLQ_URL`, `HL_ANALYTICS_OPERATOR_DB_URL` (rebuild CLI only), `HL_MIN_COHORT_SIZE`; every endpoint must be loopback.
`analytics.ps1 refresh|rebuild` are operator tools. `demo.ps1 analytics` runs 18 checks. See [ANALYTICS_SERVICE.md](ANALYTICS_SERVICE.md). Note: injected-clock demos reset the single delivery-watermark
row before and after Part B (a future value would otherwise finalise real participations early).

## Recommendation Service (Phase 3F)

`migrate.ps1 -Service recommendation` creates the schema (migration 0002; Activity needs 0006). `services.ps1 start` starts it on :8006 with `HL_ACTIVITY_URL` and `HL_ANALYTICS_URL` set to the local
Activity and Analytics services (both are called with the caller's own token; if either URL is unset, generate/accept answer 503 `NOT_CONFIGURED`). Recommendations need the Analytics projection, so start the emulator
(`emulators.ps1 start`, `analytics.ps1 init`) and run `events.ps1` (or `events.ps1 once`) so that Activity events reach Analytics. Optional settings: `HL_TTL_DAYS` and `HL_COOLDOWN_DAYS` (default 14).
`demo.ps1 recommendation` runs 22 checks: Part A against the running services (real clock: wearable event, real recommendation-input, insufficient history, unauthorised access), Part B in-process
with an injected clock and SYNTHETIC four-week histories created through the Activity API (R1, R2, R3, acceptance, retry, stale, dismissal, lost-response recovery, isolation). No recommendation is ever
inserted by hand. See [RECOMMENDATION_SERVICE.md](RECOMMENDATION_SERVICE.md).

## Activity Service workflow (Phase 3B)

The Activity Service needs only the **public** key (`HL_JWT_PUBLIC_KEY_FILE`, passed by `services.ps1`).

```powershell
.\scripts\dev\migrate.ps1                         # activity: 0001 baseline -> 0002 activity schema
.\scripts\dev\services.ps1 start -Only user
.\scripts\dev\services.ps1 start -Only activity
.\scripts\dev\demo.ps1 seed
.\scripts\dev\demo.ps1 activity                   # live HTTP part + injected-clock part
.\scripts\dev\scheduler.ps1 once                  # materialise occurrences, close overdue days
.\scripts\dev\services.ps1 stop
```

Regenerate contracts after changing routes, schemas or events: `python scripts/dev/export_openapi.py` and
`python scripts/dev/export_event_contracts.py` (tests compare both with the code). Run them from a shell
with the AWS environment scrubbed (the local guard refuses to start otherwise). Compose additionally needs
`HL_JWT_PUBLIC_KEY_PEM`. See [ACTIVITY_SERVICE.md](ACTIVITY_SERVICE.md).

## Docker Compose / CI

Compose needs these variables in the shell or an untracked env file (never commit values): `POSTGRES_PASSWORD`, `HL_PW_<ROLE>` for the eleven database roles listed in `infra/db/bootstrap.sql`, `HL_JWT_PRIVATE_KEY_PEM`, `HL_JWT_PUBLIC_KEY_PEM`, `HL_PARTNER_MASTER_KEY`. `scripts/ci/gen_ci_secrets.sh` shows how a disposable run generates them (GitHub Actions only). Use the origin `http://127.0.0.1:3000` (override `HL_FRONTEND_ORIGIN` only if the browser uses another origin; non-loopback http hosts break the session cookie). Stop the native stack before starting Compose (same ports). The manual workflow `.github/workflows/compose-e2e.yml` has run successfully on a hosted runner (21 of 21 browser tests).
