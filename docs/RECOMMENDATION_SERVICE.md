# Recommendation Service (Phase 3F)

Deterministic, explainable schedule recommendations for one habit at a time. Rules R1, R2 and R3 are the approved ADR-016 definitions
(section 3.5 of the business-definitions review). No machine learning, no external provider, no hard-coded output.

> Status: verified **locally** (real PostgreSQL roles, DynamoDB/SQS emulator). Nothing here has run on AWS.

## 1. Responsibilities and boundaries

| Concern | Owner |
|---|---|
| Proposals, their lifecycle, acceptance history | Recommendation Service (schema `recommendation`) |
| Historical statistics | Analytics `GET /habits/{id}/recommendation-input` — the **only** statistics read |
| Schedules and every schedule change | Activity `GET /habits/{id}`, `PATCH /habits/{id}/schedule` |
| Identity | JWT (public key only); the caller's token is forwarded to Activity and Analytics for the caller's own request and never stored |

The service reads no other service's tables, no DynamoDB, holds no signing key and has no database privilege outside its own schema.

## 2. API (`/api/recommendation/v1`, Bearer token on every call)

| Method and path | Purpose |
|---|---|
| `POST /recommendations/generate {habit_id}` | Evaluate the rules; at most one active proposal per habit; idempotent |
| `GET /recommendations?status=&habit_id=&limit=` | The caller's recommendations, newest first (all statuses: also the history) |
| `GET /recommendations/{id}` | One recommendation plus its status history |
| `POST /recommendations/{id}/accept` | Apply through Activity as one new schedule version; idempotent and retry-safe |
| `POST /recommendations/{id}/dismiss {reason?}` | Dismiss an active recommendation |

`generate` always answers 200 with an `outcome`: `RECOMMENDED`, `EXISTING`, `INSUFFICIENT_HISTORY` (with `needs`),
`NO_QUALIFYING_RECOMMENDATION`, or `BLOCKED` with a `reason` (`PENDING_SCHEDULE_CHANGE`, `HABIT_ARCHIVED`, `ANALYTICS_BEHIND`, `DATA_INCOMPLETE`,
`DISMISSED_COOLDOWN`). Real failures are problem+json: 404 (unknown or not yours), 409 (`STALE_RECOMMENDATION`, `RECOMMENDATION_DISMISSED`,
`ALREADY_ACCEPTED`, `ACCEPTANCE_IN_PROGRESS`), 503 (`UPSTREAM_UNAVAILABLE`, `NOT_CONFIGURED`, `DEPENDENCY`). Full schema: `docs/openapi/recommendation-service.json`.

## 3. Eligibility and the observation window

Window `[today-28, today-1]` in the habit's local calendar, **only occurrences generated under the current schedule version** (a schedule change restarts the evidence).
Eligible when the window holds at least **14 closed** and at least **8 DONE** occurrences. OPEN and future occurrences never count (Analytics projects closed occurrences only).
Below that: `INSUFFICIENT_HISTORY` with `{closed_required, closed_observed, done_required, done_observed}`; nothing is stored.

All thresholds are integer comparisons (`>= 40 %` is `5 n >= 2 N`), never rounded floats.

## 4. The rules

Activity has no separate target time, so the **target time of a schedule is its `window_start`** (decision D-1).

**R1 timing.** Twelve fixed two-hour local buckets of completion times. Fires when the best bucket holds >= 40 % of completions, the bucket containing the target time
holds < 50 %, and the difference is >= 20 percentage points (at least 8 timed completions). Best-bucket ties: the bucket whose centre is nearest the target time, then the earlier
bucket. Proposal: the window start moves to the first hour of the best bucket; the end is kept when it still covers the bucket, otherwise start + 2 h, never later than 23:59.
*Example:* window 07:00-21:00, 28 completions around 18:30 -> best bucket 18:00-20:00 holds 28 of 28 (100 %), the 06:00-08:00 bucket 0 -> proposal 18:00-21:00.
*Boundary:* 10 completions, best 6, current 4 -> exactly 20 pp -> fires; best 5, current 4 -> 10 pp -> does not.

**R2 frequency reduction.** A scheduled weekday with >= 4 closed occurrences and a rate < 40 % while the overall rate is >= 60 %. Lowest rate wins; ties: more closed
occurrences, then the earlier ISO weekday. Never removes the last weekday; DAILY is seven weekdays (removing one gives `WEEKLY_DAYS` with six); unscheduled weekdays are ignored.
*Example:* Mon-Fri, Tuesdays 1 of 4 (25 %), overall 17 of 20 (85 %) -> remove Tuesday. *Boundary:* weekday 2 of 5 = 40 % does not fire; overall 12 of 20 = 60 % does, 11 of 20 does not.

**R3 frequency increase.** Never for DAILY. Requires the general eligibility, >= 90 % over the preceding 21 days (`[today-21, today-1]`) and >= 6 DONE over the preceding 7 days.
Best scheduled weekday = highest rate, ties: more closed occurrences, then the lower ISO weekday. Added day = the next unscheduled weekday after it, scanning forward cyclically.
Seven scheduled weekdays normalise to DAILY. *Example:* Mon-Sat, 18 of 18 over 21 days, 6 in 7 days -> best day Monday (tie) -> add Sunday -> DAILY.
*Observation:* six DONE in seven days is only reachable with a six-day schedule (a seven-day span contains each weekday once), so in practice R3 offers the last missing weekday.

**Selection.** Several rules may qualify; one proposal is kept: highest confidence, ties R1, R2, R3. `confidence = min(1, closed/28) x (margin_pp/100 + 0.5)` with margin = R1 best minus
current share, R2 overall minus weekday rate, R3 21-day rate minus 90. It is a **ranking score that can exceed 1, not a probability**.

## 5. Data model (`recommendation` schema, migration 0002)

`recommendations`: id, tenant, user, habit, rule, type, algorithm_version, status, source schedule version (id and number), observation window and as-of date, Analytics freshness
(`summary_revision`, `dashboard_version`, `summary_updated_at`), original and proposed schedule, evidence, explanation, confidence, fingerprint, created/expires/decided timestamps,
dismiss and stale reasons, accepted schedule version (id, number, effective date). `status_history`: append-only transitions. Constraints: one open (`ACTIVE`/`ACCEPTING`) proposal per habit
(partial unique index), shape checks for accepted/decided rows, immutable proposal columns (trigger), append-only history. No foreign keys to other schemas.

Lifecycle: `ACTIVE -> ACCEPTING -> ACCEPTED | STALE`; `ACTIVE -> DISMISSED | STALE | EXPIRED`. Decided statuses never change. `ACCEPTING` is the durable "acceptance started" marker.

The **fingerprint** (sha-256 of habit, source version, rule, proposed schedule) is the stable identity. An identical open proposal is returned instead of duplicated; a different one
replaces the open one (which becomes `STALE`, reason `REPLACED`). A dismissed proposal is suppressed for 14 days when the fingerprint is unchanged; a changed schedule or changed evidence
yields a different fingerprint and is not suppressed. Proposals expire after 14 days.

## 6. Acceptance, staleness, idempotency

1. `begin_accept` (own database, commits): `ACTIVE -> ACCEPTING` (expired proposals become `EXPIRED` and the call is 409).
2. First attempt only: advisory check against Activity (habit active, no pending change, version in force equals the source version). Failure marks the proposal `STALE` and returns 409.
3. Activity `PATCH /schedule` with `Expected-Schedule-Version` (the source version), `Idempotency-Key` (the recommendation id) and `X-Schedule-Source: RECOMMENDATION`.
   Activity evaluates both **atomically under the habit row lock**: the highest live version number (pending ones included) must equal the expected version, otherwise 409
   `SCHEDULE_VERSION_CONFLICT`; a repeated key returns the version already created (`Idempotent-Replay: true`) and never creates another; the same key with a different schedule is 409.
   The new version is immutable and effective at the **next local midnight**; history and all occurrences are untouched.
4. `complete_accept` (own database): `ACCEPTING -> ACCEPTED` with the Activity version reference.

| Situation | Result |
|---|---|
| Repeated or concurrent acceptance | One version; every call 200 (`replayed` true on repeats) |
| Acceptance racing dismissal | Row lock decides: one winner, the other gets 409 |
| Manual edit before acceptance, or racing it | 409 `STALE_RECOMMENDATION`; the manual change is never overwritten |
| Pending schedule change | Generation is `BLOCKED`; acceptance is stale |
| Activity unreachable before commit | 503, status `ACCEPTING`, retry completes it |
| Activity committed, response lost | 503, `ACCEPTING`; the retry gets the replay (`replayed: true`), no second version |
| Activity committed, Recommendation failed to record it | 503/`ACCEPTING`; the retry replays and records it |
| Expired, dismissed or stale proposal | 409; it can never be applied later |

Only `{recommendation id, status}` survives a failure: **no token is stored**. Recovery is the user's authenticated retry of the same request; there is no background reconciler
(it would need a credential). **Consistency boundary:** Activity's check is authoritative and atomic; the Recommendation record and the Activity version are two commits, so between them
the state is `ACCEPTING`. The evidence is a snapshot: validity is source version plus age, not recomputation, so a proposal may rest on numbers a day or two old, but it can never overwrite a newer schedule.

## 7. Authorization and database

Verified JWT only; identity fields in bodies or headers are rejected (422/403). Recommendations are private to their owner: other users, other tenants **and tenant administrators** receive 404.
PostgreSQL: forced row-level security on both tables (policy: tenant **and** user), `svc_recommendation` has SELECT only plus EXECUTE on eight functions (all `SECURITY DEFINER`, pinned
`search_path`, no PUBLIC execute, identity from the transaction-local context), no INSERT/UPDATE/DELETE, no access to other schemas (and the others none to this one). Tested as the real runtime role.
Trust boundary: RLS limits bugs and injection; it does not protect against someone who holds the role's credentials.

## 8. Operations

`migrate.ps1 -Service recommendation`; `services.ps1 start` (sets `HL_ACTIVITY_URL`, `HL_ANALYTICS_URL`); settings `HL_TTL_DAYS`, `HL_COOLDOWN_DAYS` (default 14). Metrics (EMF):
`RecommendationGenerated{Rule}`, `RecommendationBlocked{Reason}`, `RecommendationInsufficientHistory`, `RecommendationNoneQualifying`, `RecommendationStale{Reason}`,
`RecommendationAccepted`, `RecommendationDismissed`, `DependencyError`. Audit lines carry ids only. Demo: `demo.ps1 recommendation` (22 checks).

## 9. Decisions and deviations (ADR-024)

* D-1 target time = `window_start`; R1 moves the window start (the earlier text proposed a target time inside the window, which Activity cannot store).
* D-2 R1 compares the share of the two-hour bucket containing the target time (the approved wording), not the earlier "within +-60 minutes" proposal.
* D-3 Staleness is detected lazily (on generate and on accept); there is no event consumer, so a listed `ACTIVE` proposal can already be stale until the next generate or accept.
* D-4 Proposals are generated on demand only (no scheduler). D-5 Dismissal cooldown 14 days on an unchanged fingerprint.
* D-6 Acceptance requires the user's authenticated retry; no stored credentials.

## 10. Limitations

Not validated on AWS; no frontend; R3 is effectively "add the last weekday" (see section 4); Analytics events older than the Phase 3E contract lack the schedule version and need an operator
rebuild (reported as `DATA_INCOMPLETE`); evidence is a snapshot; the wearable path is covered by the native demo, not by a Recommendation integration test; a freshness race between
Analytics and Activity cannot be eliminated, only bounded as described in section 6.
