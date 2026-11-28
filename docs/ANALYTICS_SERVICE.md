# Analytics Service (Phase 3E)

Owns the DynamoDB **projection** (ADR-008: derived, rebuildable, recomputed on write) and read-only analytics APIs. Port 8005, no relational
schema. Contract: [openapi/analytics-service.json](openapi/analytics-service.json); consumed events: [../contracts/events](../contracts/events).

**Verified locally vs cloud-gated.** Everything here ran against the local emulator (moto: DynamoDB + SQS, loopback endpoint, real boto3 SDK calls) and the real
PostgreSQL roles. Nothing was validated against real DynamoDB, SQS, EventBridge, Lambda or IAM; the emulator limitations are listed below.

## Source-to-projection lineage (what each projection is built from)

| Projection | Authoritative owner | Source events (contract v1) | Fields actually used |
|---|---|---|---|
| closed-occurrence fact | Activity | `activity.occurrence.completed / missed / corrected` | `habit_id`, `user_id`, `local_date`, `status`, `state_version`, `completed_at`, `late`, **`schedule_version_id`, `timezone` (Phase 3E additive)**, envelope `tenant_id`, `event_id`, `correlation_id` |
| habit metadata, schedule versions | Activity | `activity.habit.created`, `activity.habit.archived`, `activity.schedule.version_created` | unit, target, status; version id/number, frequency, weekdays, window, timezone, `effective_from_utc`, `superseded_version_ids`, **`user_id` (additive)** |
| summary, cohort rows | derived | recomputed from facts | - |
| challenge, participation | Challenge | the 7 `challenge.*` events | `entity_version`, status, progress, finalized/reconciled, visibility, target (progress is the Challenge Service's own value; Analytics never awards credit) |
| ignored | - | `activity.habit.updated` (names only) | - |

All 14 upstream event types were reviewed; a contract test fails if one is neither consumed nor explicitly ignored.
**Gaps found and how they were closed (smallest backward-compatible change):** occurrence events had no schedule version or zone, so a local completion hour could only be
guessed from the user's CURRENT schedule (forbidden by ADR-016): two optional fields were added. `schedule.version_created` had no owner: optional `user_id` added.
OPEN occurrences emit no event, so Analytics knows only closed days (the dashboard says so). Habit/user names, aliases and e-mail addresses are not in any event, so the
cohort's "top streaks by alias" is served as **anonymous ranks** and challenge leaderboards carry rank + progress only (aliases stay in the Challenge Service). Events written
before the extension lack those fields: occurrence events are projected with timing gaps flagged (`timing_gaps`), a schedule event without `user_id` is parked as
`NEEDS_REBUILD`; a rebuild from the snapshot fills both.

## DynamoDB design (table `habitloop-analytics`, on-demand, one GSI)

Keys `PK`/`SK` (strings); `GSI1PK`/`GSI1SK`. No Scan anywhere (a test records every SDK operation).

| Item | PK | SK | Access / authorisation boundary |
|---|---|---|---|
| fact | `T#<tenant>#U#<user>` | `H#<habit>#D#<yyyy-mm-dd>` | Query `begins_with H#<habit>#D#` (or `between` for a week); partition built from the TOKEN |
| habit meta / schedule version | same | `HM#<habit>` / `HV#<habit>#<n:04d>` | GetItem / Query `begins_with HV#<habit>#`; `HM` also holds `superseded_ids` (string set) |
| habit summary | same | `HS#<habit>` | GetItem; Query `begins_with HS#` for the dashboard; sparse GSI1 `SUMDATE#<as_of_date>` for the operator refresh |
| dashboard token | same | `DASH` | GetItem; `ADD` freshness/ETag counter (not an analytic) |
| participation marker | same | `CHP#<challenge>` | Query `begins_with CHP#` (my challenges) |
| cohort member / user-week | `T#<tenant>#COHORT` | `M#<user>` / `W#<yyyy-Www>#U#<user>` | Query `begins_with M#` and `W#<week>#`; tenant from the TOKEN |
| challenge / participation | `CH#<challenge>` | `META` / `P#<user>` | GetItem; GSI1 `CH#<c>` / `S#<999999-progress:06d>#<user>` ranks best first; rank = `count(GSI1SK < mine)+1` |
| processing record | `EVT#<event_id>` | `C#analytics` | claimed before, acknowledged after the projection (`IN_PROGRESS` -> `DONE`/`CONFLICT`/`NEEDS_REBUILD`), TTL 14 days |
| rebuild state | `RB#<tenant>#<user>` | `STATE` | operator only |

Deviations from the Phase 1 sketch (doc 04): separate prefixes (`HM#/HV#/HS#`) so habits list with one Query; per-user **week items** in the cohort partition instead of
`ADD`-incremented cohort counters (recomputable, no drift); no separate STREAK/TIMING/W# items (all in the summary, the exact completions are re-derived from facts at read).
Facts are retained without TTL (a retention policy is a limitation).

**Concurrency and idempotency.** Facts/challenges/participations: conditional put `attribute_not_exists(PK) OR version < :v` (older never overwrites newer; equal version +
different content = conflict). Participation + per-user marker: one `TransactWriteItems`. Derived items (summary, member, user-week): recomputed from facts, written with
compare-and-set on `rev`, retried on loss. The processing record is acknowledged LAST, so a crash between any two steps leaves it `IN_PROGRESS` and the redelivery completes the
fan-out (tested at every step boundary and with a simulated DynamoDB outage). Only a `DONE` record short-circuits a duplicate.

## Formulas (ADR-016; fractions vs percentages are fixed by field name)

* `completion_rate` = DONE / (DONE + MISSED) **as a fraction 0..1** (4 decimals); `null` without closed occurrences. OPEN/future days are not facts.
* `consistency_score` = `100 x (recent14 DONE + 0.5 x older14 DONE) / (recent14 closed + 0.5 x older14 closed)` **as a percentage**, recent14 = `[today-13, today]`, older14 =
  `[today-27, today-14]` in the habit's local dates; `null` when the denominator is 0. Example: 5 DONE/7 closed recently and 2 DONE/6 closed before = `100 x 6 / 10 = 60.0`.
* streak: consecutive scheduled DONE facts ending at the latest closed one; a MISSED breaks it; days without an occurrence are absent (never missed); `longest` is retained; a
  late MISSED-to-DONE correction recomputes both.
* trend: 8 ISO weeks (Monday-Sunday, ISO week-year) ending with today's week, oldest first; weeks without closed occurrences keep `rate = null`.
* freshness: `today` is the habit's current-schedule local date. Summaries record `as_of_date`; a read (read-repair) or `analytics.ps1 refresh` (sparse GSI, no scan) recomputes any
  summary computed for another date, so yesterday's windows are never served as current without any event.

## Cohort (tenant)

Population: members of the CALLER'S tenant (from the token) with at least one closed occurrence in the ISO week ("active"); users without closed occurrences are excluded, not counted as
zero. Metric: mean of each active member's own completion rate this ISO week (UTC date) vs the previous week, `participation_count` (members currently in at least one challenge),
`top_streaks` as anonymous ranks with `is_me`. Minimum cohort size 3 (`HL_MIN_COHORT_SIZE`, an assumption: no value was previously specified): below it only the caller's own week is
returned (`insufficient_cohort`). Challenge communities are not in the events, so only the tenant scope exists. A public-challenge cohort exposes rank and progress only.

Privacy rules confirmed in Phase 3F (and pinned by tests): tenant-only; the group needs **three distinct users with a closed occurrence in the week** (a user with several occurrences counts once;
members without closed occurrences do not count); below that the response says so and exposes only the caller's own week; the endpoint takes no filters (query parameters are never read),
so the group cannot be narrowed to isolate someone; there are no individual statistics (top streaks are anonymous ranks); private habit analytics belong to the owner alone, tenant administrators
included (404). A minimum cohort size is a disclosure-control heuristic and does **not** guarantee anonymity: with three members, one member who knows their own value and the average can infer the
sum of the other two.

## Challenge analytics

`GET /challenges/{id}/progress`: public challenges are visible to any authenticated user, private ones to participants and administrators of the owning tenant (else 404).
Returns the challenge rules/status, participant count, the caller's own status/progress/rank/finalized/reconciled and a rank/progress/is_me leaderboard (ties share a rank; people who
left are not ranked). A correction applied after finalisation arrives as a higher `entity_version` and replaces the projection (verified end to end).

## API (`/api/analytics/v1`, Bearer JWT, read-only)

`GET /dashboard`, `/habits/{id}/summary`, `/habits/{id}/timing-profile`, `/habits/{id}/recommendation-input`, `/cohort`, `/challenges/{id}/progress`. There is no endpoint that
accepts events, refreshes or rebuilds (the Phase 1 sketch's `POST /admin/rebuild` was deliberately replaced by an operator CLI). Keys come from the verified token; `X-Tenant-Id`/`tenant_id`
overrides are 403; another user's or tenant's habit, even for a tenant administrator, is 404.

## Recommendation Service contract (Phase 3F input)

`GET /habits/{id}/recommendation-input` returns, without computing any recommendation: the current schedule version (id, number, frequency, weekdays, window, zone, effective date), the
observation window `[today-28, today-1]` with closed/DONE/MISSED counts, `last_21_days` and `last_7_days` statistics, the timing profile (12 local two-hour buckets, the exact completions
with local minute, ISO weekday, schedule version and `late`, and per-weekday closed/DONE/rate), `data_gaps` and freshness (`as_of_date`, summary revision, dashboard version). The exact
completion list is part of the contract. Unit and target come from `habit.created`.

**Phase 3F additive extension.** The approved rules evaluate only occurrences of the habit's CURRENT schedule version, which the unscoped blocks above cannot express, so the response gains
`version_scoped`: `schedule_version_id`, the same observation/21-day/7-day statistics, per-weekday statistics, timing buckets and completions, restricted to occurrences generated under that
version; and `data_gaps.facts_without_version` (closed occurrences from events older than the Phase 3E contract, excluded from the scoped block; an operator rebuild repairs them). Existing
fields are unchanged.

## Rebuild and recovery (operator only)

`python -m hl_analytics.ops rebuild --tenant T --user U | --challenges | --all` (`scripts/dev/analytics.ps1`) reads the authoritative PostgreSQL state through six read-only
`SECURITY DEFINER` export functions (`activity.export_scopes/habits/history`, `challenge.export_challenges/participations/user_participations`) executable only by
`svc_analytics_operator` (no table privileges, no other schema usable). **Event history alone is not sufficient** (outboxes are delivery buffers and old events lack the new fields), so the snapshot is
the source of truth. Order: mark `RUNNING`, purge the scope, read the snapshot AFTER the purge, load with version-guarded writes (a newer live event is never overwritten), recompute once,
mark `COMPLETE`. Tested: equivalence with the live-built projection, recovery after total loss, an interrupted rebuild (visible `RUNNING`, rerun completes), and a newer live event during a rebuild.
Remaining assumption: the Challenge row version also changes on updates that emit no event, so a rebuilt `entity_version` may exceed the last live one (values are identical).

## Authorization and planned IAM (locally verified vs planned)

Verified: tenant/user keys from the token only; same-tenant isolation (separate partitions); override rejection; public/private challenge rules; cohort aggregates only; no write
surface; operator separation. DynamoDB has no row-level security, so isolation is application logic plus key construction; a compromised service credential could read any partition.
**Planned (not verified) IAM:** API role `dynamodb:GetItem/Query` on the table and `.../index/GSI1`; consumer role `GetItem/PutItem/UpdateItem/DeleteItem/TransactWriteItems/Query` plus
`sqs:ReceiveMessage/DeleteMessage/ChangeMessageVisibility` on the analytics queue only; operator role additionally the DB export functions; no wildcard resources. IAM cannot enforce tenant isolation here
(`dynamodb:LeadingKeys` conditions would need the caller's tenant, which only the application knows from the token).

## Observability

Structured audit events (`analytics.event.applied|stale|invalid|conflict|needs_rebuild`, `analytics.access.denied`) carry the event's correlation id; metrics (EMF abstraction):
`EventApplied/Stale/Duplicate/Ignored/Invalid/Conflict/NeedsRebuild`, `ProjectionLatencyMs`, `ProjectionLagSeconds` (freshness), `ProjectionFailure`, `EventDeadLettered`,
`ProjectionRefreshed`, `CasRetry`, `AuthorizationDenied`, `CohortRead`. Future CloudWatch mapping: namespace `HabitLoop/Analytics`, alarms on `ProjectionLagSeconds` p95 > 5 (the ADR-008 target)
and `EventDeadLettered` > 0. No tokens, secrets or e-mail addresses are logged.

## Emulator limitations (what moto cannot validate)

TTL expiry is not enforced; consistency/throttling/provisioned-capacity behaviour, `TransactWriteItems` conflict timing, GSI propagation delay and 400 KB item limits are not modelled faithfully;
SQS visibility timeouts, `maxReceiveCount` redrive and FIFO/ordering are not exercised (the consumer's own receive-count and dead-letter logic is); IAM is not evaluated. Concurrency tests prove the
compare-and-set logic under the emulator's serialisation, not DynamoDB's.

## Running locally

```powershell
.\scripts\dev\pg.ps1 start; .\scripts\dev\migrate.ps1; .\scripts\dev\emulators.ps1 start
.\scripts\dev\analytics.ps1 init                      # table + queues in the emulator
.\scripts\dev\services.ps1 start -Only user; ... activity; ... challenge; ... integration; ... analytics
.\scripts\dev\events.ps1 once                         # relays, handler, worker and the analytics consumer (fan-out only while the emulator runs)
.\scripts\dev\demo.ps1 analytics                      # 18 checks
.\scripts\dev\analytics.ps1 refresh | rebuild -Tenant T -User U | rebuild -Challenges
```
