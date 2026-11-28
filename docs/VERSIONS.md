# Versions (as installed and verified on 2026-11-27)

## Runtimes
| Component | Version | Notes |
|---|---|---|
| Python | 3.14.6 | all Python dependencies below resolved and installed on 3.14 (no fallback needed) |
| uv | 0.13.6 | |
| Node.js / npm | 24.19.0 / 11.17.0 | |
| PostgreSQL (portable) | 17.12 (EDB build `17.12-2`, Windows x86-64 zip) | see integrity below |

### PostgreSQL integrity
Source: EDB "PostgreSQL binaries" download page (`get.enterprisedb.com`). The archive's SHA-256
(`520c8c6f...df91`) matched the checksum file EDB publishes next to the archive, and the extracted
`postgres.exe`, `initdb.exe`, `pg_ctl.exe` and `psql.exe` carry a valid Authenticode signature from
EnterpriseDB Corporation. Runs without a service or admin rights, bound to `127.0.0.1:54329`.

## Python (from `uv.lock`)
fastapi 0.165.0 · starlette 1.10.0 · uvicorn 0.54.0 · pydantic 2.14.4 · pydantic-settings 2.16.3 ·
SQLAlchemy 2.1.9 · Alembic 1.20.1 · psycopg / psycopg-binary 3.3.9 · PyJWT 2.15.1 ·
cryptography 50.0.2 · argon2-cffi 25.1.0 · httpx 0.29.0 · boto3 1.44.12 · moto 5.2.6 ·
pytest 9.2.0 · pytest-cov 7.1.0 · ruff 0.17.6 · mypy 2.4.1 · PyYAML 6.0.4 (+ types-pyyaml). Phase 3F added no new packages and no version changes (`httpx` was already a workspace dependency of the Recommendation Service scaffold). Phase 3E added no new packages and no version changes (`tzdata` was declared for the Analytics Service; `uv lock --offline` recorded that single dependency edge). Phase 3D added no new packages and no version changes: `tzdata` (Challenge), `httpx` (Integration) and `boto3` (common, for the EventBridge adapter) were declared in the member `pyproject.toml` files and `uv.lock` was refreshed offline (`uv lock --offline`), which only recorded those three dependency edges. Phase 3C added no new packages (the Challenge Service uses the already-installed httpx and time-zone data; `tzdata` is not yet declared in its pyproject, a lock change was deliberately not made). Phase 3B added no new packages (the Activity Service declares `tzdata` explicitly). Phase 3A added no new packages: `tzdata` (already a transitive
dependency) is now declared explicitly by the User Service for time-zone validation.
Known warning: `starlette.testclient` reports that httpx is deprecated in favour of `httpx2`.

## Frontend (from `frontend/package-lock.json`)
svelte 5.59.2 · @sveltejs/kit **2.70.4** · @sveltejs/adapter-node 5.5.8 · @sveltejs/vite-plugin-svelte 6.2.4 ·
vite 7.3.8 · vitest 5.1.2 · jsdom 31.0.1 · lit 3.3.3 · typescript 6.0.3 · svelte-check 4.7.8 ·
eslint 10.15.0 · typescript-eslint 8.74.0 · eslint-plugin-svelte 3.24.1 · prettier 3.10.1 ·
prettier-plugin-svelte 4.2.0 · @playwright/test 1.65.1 (runner only, no browsers) · @types/node 26.6.11 · globals 17.14.0.

### Deviation: SvelteKit pinned to the 2.x line
`@sveltejs/kit` 3.4.1 is the registry's `latest`, but its conventions differ (configuration moved into
the Vite plugin, hooks/param-matcher types moved, tsconfig resolution) and the installed
`svelte-check` did not resolve its `$lib` aliases. The registry maintains a `version-2` tag (2.70.4), so
the project uses that with Vite 7 and vite-plugin-svelte 6. Revisit when moving to SvelteKit 3.

### Note on npm lifecycle scripts
npm 11 reported that `esbuild`'s postinstall script was not run (script allow-listing). Builds, tests
and the dev server work without it; nothing was force-approved.

## Docker images referenced (UNVERIFIED - never pulled)
`python:3.14-slim`, `node:24-slim`, `postgres:17`, `nginx:1.27-alpine`, `motoserver/moto:latest`.
