# Activity Service (Phase 3B)

Owns habits, immutable schedule versions, scheduled occurrences, manual activity logs and the
activity lifecycle events. Port 8002, schema `activity`, runtime role `svc_activity`.
Contract: [openapi/activity-service.json](openapi/activity-service.json) (a test compares it with
the code) and [../contracts/events](../contracts/events) (event JSON Schemas, also test-checked).

## Authentication and ownership

* The User Service is the only issuer and the only holder of signing material. The Activity
  Service verifies every token independently with a **public key only** (`HL_JWT_PUBLIC_KEY_FILE|_PEM`):
  ES256 pinned, issuer, audience, expiry and required claims checked. Without a usable public key
  readiness fails (503). No call to the User Service is made per request.
* Tenant, user and role come only from the verified token. A tenant override header or query
  parameter is 403 `TENANT_OVERRIDE`; unknown body fields (for example `user_id`) are 422.
* Habits are private to their owner (tenant **and** user). Administrators get no extra access.
  Another user's or tenant's habit, occurrence or log is 404, never 403.
* Tokens never appear in events, outbox rows or logs.

## API (`/api/activity/v1`)

| Method and path | Purpose |
|---|---|
| POST `/habits` | create a habit with its first schedule version (201) |
| GET `/habits?status=ACTIVE\|ARCHIVED\|ALL` | list own habits |
| GET, PATCH `/habits/{id}` | read; update name, description, unit |
| POST `/habits/{id}/archive` | archive (idempotent) |
| PATCH `/habits/{id}/schedule` | new schedule version, effective at the next local midnight |
| GET `/habits/{id}/schedule-versions` | full version history |
| GET `/habits/{id}/occurrences?from&to` | scheduled occurrences |
| GET `/occurrences/today` | occurrences whose local day contains now |
| GET `/occurrences/{id}` | one occurrence |
| POST `/occurrences/{id}/missed` | explicit OPEN to MISSED (idempotent) |
| POST `/habits/{id}/logs` | record activity; **`Idempotency-Key` header required** |
| GET `/habits/{id}/logs?before&limit` | log history, newest first |

Errors are `application/problem+json` with a stable `code` (for example `SCHEDULE_UNCHANGED`,
`CORRECTION_WINDOW_CLOSED`, `IDEMPOTENCY_KEY_REUSED`, `ALREADY_DONE`, `HABIT_ARCHIVED`).

## Habit rules

The target (value) is fixed at creation; name, description and unit can change. Archiving removes only
not-yet-closed OPEN occurrences that have no logs; closed occurrences and every log are kept.

## Schedule semantics (ADR-016)

* DAILY is all seven weekdays; WEEKLY_DAYS is one to six distinct weekdays (1 = Monday); seven
  distinct weekdays normalise to DAILY. A window (start, end) stays inside one local day. Time
  zones are IANA names.
* DST: a local time in a gap moves forward; an ambiguous local time uses its first occurrence.
  Days are 23 or 25 hours long where the clock changes.
* Versions are **immutable**; only the one-time `superseded_*` markers are ever set. A schedule edit
  takes effect at the next local midnight of the zone currently in force. The new version starts on
  the first local date, in its own zone, that begins at or after that instant, so consecutive versions
  never overlap (a zone change can leave a gap of under a day). Several edits before the boundary
  supersede earlier pending versions (latest wins). An unchanged schedule is 409 unless a pending
  version exists.
* Today's occurrence always finishes under the schedule it was created for. Earned history is never
  rewritten by a later schedule edit.

## Occurrences and states

Fourteen local days ahead are materialised (idempotent, unique per habit and local date). Each row
stores `day_start_utc`, window bounds, `closes_at` (the start of the next local day) and
`late_deadline` (`closes_at` plus exactly 24 elapsed hours).

States: OPEN, DONE, MISSED. Allowed transitions: OPEN to DONE, OPEN to MISSED, MISSED to DONE. DONE never
regresses. The rules are enforced by a database trigger, and `state_version` increases by one on every
change. There is no fractional credit: quantities are recorded in `progress_value`, credit is binary.
COMPLETED applies only to challenge participation (a later phase).

## Logging rules

* The **event time** (`logged_at`, default now) selects the occurrence by local date; the server's
  **ingestion time** decides the deadline. More than two minutes in the future is 422; a date with no
  occurrence is 404.
* If the occurrence is OPEN and ingestion time is at or after `closes_at` it is first closed as MISSED,
  then the log is applied. Ingestion after the late deadline is 409 `CORRECTION_WINDOW_CLOSED`
  (the deadline is inclusive) and rolls everything back, including the auto-close.
* Reaching the target makes the occurrence DONE: transition COMPLETED from OPEN, CORRECTED from MISSED.
  `late` is true when ingestion was at or after `closes_at`.
* Idempotency: unique per tenant, user, source and key, with a request fingerprint. The same key and the
  same payload replays the original result (200, `duplicate=true`, no second event); the same key with a
  different payload is 409. A value may be omitted only when the target is 1.
* Concurrency: the occurrence row is locked first, so concurrent completions produce one transition and one
  event, and concurrent identical requests are recorded once.

## Events (transactional outbox)

Written to `activity.outbox` in the same transaction as the state change. A **local** relay (`hl_activity.relay`, see CHALLENGE_SERVICE.md) delivers them at least once to the Challenge inbox; the AWS pipeline is a later phase.
Types (schema version 1): `activity.habit.created|updated|archived`, `activity.schedule.version_created`,
`activity.occurrence.completed|missed|corrected`. Occurrence events carry the full state plus
`state_version`, so consumers can apply them last-writer-wins. Payloads contain identifiers and state
only: no names, descriptions, notes, e-mail addresses or tokens. Duplicates, partial progress and failed
requests emit nothing. The runtime role cannot read the outbox; the relay role reaches it only through four narrow functions.

## Database and isolation

Tables `habits`, `habit_schedule_versions`, `occurrences`, `activity_logs`, `outbox` (migration 0002).
Row-level security is enabled **and forced**; the runtime role has SELECT only, scoped by the
transaction-local `app.tenant_id` and `app.user_id` (no context, no rows). All writes go through
`SECURITY DEFINER` functions with a pinned `search_path`; `EXECUTE` is revoked from PUBLIC and
granted only to `svc_activity`. Function identity comes from the context, never from parameters.

**Trust boundary:** RLS and the function API protect against application bugs and injection. They do not
protect against an attacker who already holds the `svc_activity` credentials and can set any context.
Since Phase 3C the three cross-tenant maintenance functions are executable only by the dedicated `svc_scheduler` role, not by the API role (migration 0003).

## Integration logging and delivery watermark (Phase 3D)

Migration `activity/0004` adds `apply_integration_log`, the **internal** contract the Integration worker uses to record a log without a user JWT
(executable only by `svc_integration_worker`; it delegates to `log_activity` with `source = 'INTEGRATION'`, so every timing and idempotency rule is
the one manual logs obey; see [INTEGRATION_SERVICE.md](INTEGRATION_SERVICE.md)), and `relay_low_watermark` (see CHALLENGE_SERVICE.md). Events caused by
integration logs carry `cause = INTEGRATION_LOG`.

## Analytics contract (Phase 3E)

Migration `activity/0005`: occurrence events gain optional `schedule_version_id` and `timezone`, `schedule.version_created` gains optional `user_id` (additive; the Analytics Service uses them to keep
history per schedule version), and three read-only export functions (Challenge adds three more) for rebuilding the Analytics projection exist for the dedicated `svc_analytics_operator` role only.

## Conditional and idempotent schedule change (Phase 3F)

Migration `activity/0006` extends `PATCH /habits/{id}/schedule` with three OPTIONAL headers, evaluated atomically in the database function under the habit row lock (existing callers are unchanged):
`Expected-Schedule-Version` (the highest live version number, pending ones included, must equal it, otherwise 409 `SCHEDULE_VERSION_CONFLICT` and nothing is created or superseded),
`Idempotency-Key` (a UUID stored on the created version, unique per habit; a repeat returns that version with `Idempotent-Replay: true`, even after later edits or an archive, and the same key
with a different schedule is 409 `OPERATION_ID_REUSED`) and `X-Schedule-Source` (`USER` default, or `RECOMMENDATION`, stored in `created_by_source`, now also returned by the version resources).
The Recommendation Service uses all three so that a concurrent manual edit is never overwritten and an ambiguous acceptance never creates a second version.

## Maintenance (stand-in for the future scheduled job)

`python -m hl_activity.maintenance --once|--loop N` (or `scripts/dev/scheduler.ps1 once|start|stop|status`)
materialises missing occurrences and closes overdue ones. It is idempotent and takes an injectable clock.
It will later run as an EventBridge-scheduled Lambda; nothing here provisions or calls AWS.

## Running locally

```powershell
.\scripts\dev\pg.ps1 start; .\scripts\dev\migrate.ps1
.\scripts\dev\services.ps1 start -Only user; .\scripts\dev\services.ps1 start -Only activity
.\scripts\dev\demo.ps1 seed; .\scripts\dev\demo.ps1 activity    # 25 checks, real tokens
.\scripts\dev\services.ps1 stop; .\scripts\dev\pg.ps1 stop
```
