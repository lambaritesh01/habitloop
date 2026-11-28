# Docker Compose: start, verify, stop (NOT YET VALIDATED)

Status: the Compose stack and the manual workflow `.github/workflows/compose-e2e.yml` have never been executed. Nothing here is a claim of runtime success.

## Services
`postgres` (roles and schemas from `infra/db/bootstrap.sql`), `moto` (AWS emulator), one-shot `migrate` and `emulator-init`, the six backend services (`user` 8001, `activity` 8002, `challenge` 8003, `integration` 8004, `analytics` 8005, `recommendation` 8006), the pipeline loops (`integration-relay`, `relay`, `worker`, `challenge-relay`, `analytics-consumer`), `scheduler`, the SvelteKit `frontend` (3000, the only browser-facing origin) and `gateway` (8080, routing stand-in for the cloud load balancer). All ports bind to 127.0.0.1. No real AWS credential is used.

## Start
Provide throwaway values (never commit them): `POSTGRES_PASSWORD`, `HL_PW_<ROLE>` for the 11 roles in `bootstrap.sql`, `HL_JWT_PRIVATE_KEY_PEM`, `HL_JWT_PUBLIC_KEY_PEM` (ES256), `HL_PARTNER_MASTER_KEY` (>= 32 chars). Then:
```
docker compose -f local/compose/docker-compose.yml build
docker compose -f local/compose/docker-compose.yml up -d
scripts/ci/wait_ready.sh 300
```
Open http://127.0.0.1:3000 (keep this exact origin; see `HL_FRONTEND_ORIGIN`).

## Browser tests
`cd frontend && npm ci && npx playwright install chromium && npx playwright test` (desktop and mobile projects; includes automated axe-core checks and JavaScript-disabled form tests). The recommendation walkthrough seeds history with `scripts/dev/seed_history.py` and pauses the `scheduler` container (set `HL_COMPOSE_FILE`, `HL_SEED_PYTHON`, `HL_PW_*`).

## Stop and clean up (this project only)
`docker compose -f local/compose/docker-compose.yml down -v --remove-orphans`

Do not run the native stack (`scripts/dev/stack.ps1`) at the same time: ports clash.
