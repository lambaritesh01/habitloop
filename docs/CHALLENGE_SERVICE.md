# Challenge Service and the local event pipeline (Phase 3C)

Owns communities, challenges, invitations, participation, the versioned progress ledger and the leaderboard.
Port 8003, schema `challenge`. Contract: [openapi/challenge-service.json](openapi/challenge-service.json) (a test
compares it with the code). The service consumes the Activity lifecycle events in
[../contracts/events](../contracts/events). **Everything here is local.** Delivery through the local relay does not
demonstrate EventBridge, SQS, IAM or any AWS behaviour, and no record is marked as published to AWS.

## Authentication and calls on the caller's behalf

* Independent JWT verification with the **public key only** (same plumbing as Activity); the User Service is the only
  signer. Tenant override headers or query parameters are 403, unknown body fields (`tenant_id`, `user_id`, ...) are 422.
* Joining validates the habit through the **Activity API** (`GET /habits/{id}` with the caller's token: Activity answers 404
  for anyone else's habit, and reports status and time zone) and reads the alias from the **User API** (`GET /users/me`).
  Both services are intended audiences (shared `habitloop-api` audience, each verifies independently) and each call is the
  caller's own action. The token is used only for these two synchronous calls; it is never stored, logged or put in an event.
  Challenge never reads Activity tables. If either service is unreachable or unconfigured, joining fails closed (503).

## API (`/api/challenge/v1`)

Communities (tenant-scoped): `POST|GET /communities`, `GET /communities/{id}`, `GET /communities/{id}/members`,
`POST /communities/{id}/join|leave`, `DELETE /communities/{id}/members/{user_id}` (community owner or tenant administrator).
Challenges: `POST /challenges`, `GET /challenges?scope=feed|mine|public&community_id&limit`, `GET|PATCH /challenges/{id}`,
`POST /challenges/{id}/cancel`. Participation: `POST /challenges/{id}/join`, `POST /challenges/{id}/leave`,
`GET /challenges/{id}/progress`, `GET /challenges/{id}/leaderboard`. Invitations: `POST /challenges/{id}/invitations`,
`GET /invitations`, `POST /invitations/{id}/accept|decline`. There is **no endpoint that accepts progress or events**.

## Visibility and authorization

* **Public** challenges: discoverable and joinable by any authenticated user of any tenant. Responses never contain the owning
  tenant or the creator (`can_manage` and the caller's own participation state only).
* **Private** challenges: visible only to the creator, administrators of the owning tenant, invitees with a pending invitation and
  participants; everybody else gets 404 (no existence leak). A plain colleague has no access. Only the creator joins without an
  invitation. Invitations are for private challenges, bound to an invitee user id of the owning tenant, single use, valid seven days;
  accepting joins without changing anyone's tenant membership.
* Managing (update, cancel, invite) is for the creator and tenant administrators of the **owning** tenant (403 for others who can see it).
* Other participants appear only as `{rank, alias, progress, is_me}` (alias = the display name snapshotted at join; ties share a rank).

## Definition rules after participants join

Name and description can always change. Target, dates, visibility and community can change only while nobody has joined (database
trigger and function check, 409 `CHALLENGE_LOCKED`). A participation's challenge, user, habit, join time, time zone and freeze instant are
immutable; the habit link cannot be changed (leave, and rejoin is not allowed). A cancelled challenge cannot be reopened; its progress is
preserved but no longer advances.

## Progress semantics (ADR-016)

* Window dates are inclusive and interpreted as the **occurrence's local date** in the participant's habit time zone. Joining is allowed
  through the final day in the participant's own zone (snapshot of the habit's zone at join).
* Credit (since Phase 3D both times must be at or after the join instant: the device-reported completion time AND the trusted
  state-change time, which closes a 2-minute future-skew loophole in activity logs): DONE occurrences of the linked habit, one ledger row per (participation, occurrence), no fractional credit. OPEN and MISSED
  never count. A MISSED to DONE correction counts. Completions whose **completion time** is before the participation's join instant earn
  nothing (`BEFORE_JOIN`); an occurrence's later correction counts if made after joining.
* `COMPLETED` is a participation status reached when progress >= target; it is sticky and progress keeps counting until the freeze.
* **Freeze:** the instant of the last eligible occurrence's late-correction deadline: the start of the day after `ends_on` in the
  participant's zone plus exactly 24 elapsed hours. Eligibility uses the event's **state-change time** (`occurred_at`), never delivery time,
  so a valid correction committed before the freeze is still applied if the event arrives later (the participation is then marked
  `reconciled_at`). `finalized_at` is set only when the freeze instant is **before the Activity delivery watermark** (see below), no
  event is queued for that participant's habit and no dead-lettered event inside the window awaits an operator. There is **no fixed
  relay-lag allowance** any more (Phase 3D replaced the 15-minute guess).

## Ledger and event consumption

`participations.progress` is a derived aggregate recomputed as `count(counted)` from `progress_ledger` on every applied event; it is never
incremented. Per event the worker, in ONE transaction: records the event id (`processed_events`), matches participations by tenant, user and
habit (other tenants and other habits never match), checks eligibility, compares `state_version` (older = ignored, equal and identical =
ignored, equal but different state = rejected, newer = applied) and updates ledger, aggregate and inbox status together. The same event id
with a different payload is refused. Duplicates, replays, out-of-order delivery and concurrent consumers (`FOR UPDATE SKIP LOCKED`, row locks
per participation) cannot double count.

## Local relay (ADR-006, local stand-in for EventBridge)

`python -m hl_activity.relay` (`scripts/dev/events.ps1`): `relay_claim` locks committed outbox rows, each event is delivered through the
`Transport` protocol (`habitloop_common.eventbus`), and only then acknowledged with `relay_ack` in the same transaction. A crash before commit
redelivers (idempotent inbox). Failures are recorded (`attempts`, `last_error`, exponential backoff, dead after five attempts) and visible via
`relay_status`. The mechanics are shared (`habitloop_common.outbox_relay.OutboxRelay`) by the Activity, Challenge and Integration relays. `published_at` plus `transport = 'local-inbox'` means "handed to the local transport". The relay and the worker never see a JWT.
The worker (`python -m hl_challenge.worker`) uses its own role, applies only inbox rows, dead-letters contract violations and retries transient
failures. Fail-closed configuration: `HL_RELAY_DB_URL`, `HL_WORKER_DB_URL`; no AWS endpoint is ever used.

## Delivery watermark and finalisation (Phase 3D)

The Activity relay reports, after each run, `activity.relay_low_watermark(now, floor)`: the instant before which **every committed Activity
event has been handed to the transport**. It is the oldest unpublished (pending or dead) outbox event's time, or "now" when nothing is pending,
and `NULL` (no advance) while a transaction that already held a transaction id when the floor was taken is still running. Challenge stores the
monotone maximum in `source_watermarks` and `finalize_participations` requires `freeze_at < watermark`. A delivery outage of any length therefore
only delays finalisation; it can never finalise early. **Residual race (documented, not hidden):** a transaction that has begun but not yet written
its first row holds no transaction id and cannot be seen; its event would arrive after the watermark and is then applied and marked `reconciled_at`
(never lost). Under constant overlapping write load the watermark advances only when no older writer is in flight (finalisation is delayed, not wrong).

## Lifecycle events (outbox, Phase 3D)

Triggers write `challenge.challenge.created|cancelled` and `challenge.participation.joined|left|progressed|completed|finalised` into
`challenge.outbox` in the same transaction as the change (so the API functions and the event worker emit consistently). Payloads carry opaque
identifiers and state only (no alias, e-mail, token or free text); `entity_version` increases on every row update so consumers apply events
last-writer-wins; the upstream correlation id is inherited when the change was caused by an event. Contracts: `contracts/events/challenge.*.v1.schema.json`.
`python -m hl_challenge.relay` (`HL_CHALLENGE_EVENTS_FILE`) publishes them to a local JSON-lines file, the stand-in consumer for the Phase 3E Analytics
Service; the API role cannot read the outbox.

## Database and roles

Migrations `challenge/0002` (schema), `challenge/0003` (watermark, outbox, lifecycle triggers); `activity/0003` (relay) and `activity/0004` (trusted integration logging, watermark). Forced RLS on every table; the API role `svc_challenge` has SELECT
only on its own rows and **no privilege on `challenges`, `inbox` or `processed_events`**; writes and cross-tenant reads go through narrow
`SECURITY DEFINER` functions (pinned `search_path`, identity from the transaction-local context, PUBLIC execute revoked). Dedicated roles:
`svc_relay` (seven challenge functions incl. the outbox relay and `record_watermark`, five activity relay functions), `svc_challenge_worker` (six worker functions), `svc_scheduler` (the three
cross-tenant Activity maintenance functions, removed from the API role). No role has table privileges beyond the SELECT policies above.
**Trust boundary:** RLS and the function API limit bugs and injection; whoever holds a role's credentials can set any context.

## Running locally

```powershell
.\scripts\dev\pg.ps1 init; .\scripts\dev\migrate.ps1          # init also creates the three background-job roles
.\scripts\dev\services.ps1 start -Only user; ... -Only activity; ... -Only challenge
.\scripts\dev\events.ps1 once                                  # relay + worker (or: events.ps1 start / stop / status)
.\scripts\dev\demo.ps1 challenge                           # 17 checks: live User + Activity + Challenge, real relay and worker
```
