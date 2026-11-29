# User walkthrough (synthetic data only)

This is the step-by-step user walkthrough of HabitLoop. Everything is **synthetic**; no real wearable, provider account or
subscription is involved; the host clock is never changed. Distinguish what has been verified:

| Evidence | Status |
|---|---|
| Server-side behaviour of every step below, over real HTTP with cookies (`frontend.ps1 native`; the whole sequence as one scenario: `walkthrough.native.test.ts`) | **Executed natively** |
| Browser journey (Lit components, JavaScript-enabled flow, accessibility, the whole walkthrough as `frontend/e2e/walkthrough.spec.ts`) | **Executed: 21 of 21 Playwright tests passed against Docker Compose on a GitHub-hosted runner** (not on the developer laptop, which has no Docker) |
| Docker Compose | **Executed on a GitHub-hosted runner** (see [DOCKER_COMPOSE.md](DOCKER_COMPOSE.md)) |
| Temporary AWS deployment | **Deployed and checked** with HTTP/API checks and manual browser validation by the owner; the browser test suite was **not** run against AWS. CloudFront and S3 hosting are not part of it (see [AWS_DEPLOYED_ARCHITECTURE.md](AWS_DEPLOYED_ARCHITECTURE.md) and [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md)) |

## Prepare

```powershell
.\scripts\dev\pg.ps1 start                      # first time: pg.ps1 init, migrate.ps1
.\scripts\dev\frontend.ps1 build
.\scripts\dev\stack.ps1 up                      # moto, six services, event pipeline, scheduler, frontend on :3000
.\scripts\dev\health.ps1                        # all six ready
```

## Sequence (each step is covered by `tests/native` unless noted)

1. **Register and sign in** – http://127.0.0.1:3000/register → "Start a new organisation" (e.g. *Demo Org*), display name *Dana*, a 12+ character password, time zone `Europe/Berlin`. You land on `/onboarding`.
2. **Dashboard** – `/dashboard`: today's activities (OPEN/DONE/MISSED), counters, consistency/streak table (an empty history shows "–", not zero), weekly trends, challenges, suggestions.
3. **Activity creation** – onboarding form or `/activities/new`: name *Morning stretch*, unit *minutes*, target *10*, every day, a window that includes the current time, zone `Europe/Berlin`.
4. **Challenge first** – `/challenges/new`: *Stretch week*, public, starts today, ends in a few days, goal **1** day. Open it (the join form tells you that your display name will be visible on public challenges) and join with *Morning stretch*. **Do this before logging**: days completed before you joined are not counted.
5. **Manual completion** – on the dashboard enter `10` and *Log progress* → DONE; the counter reads `1 / 1`. Submitting the same form twice records one log (idempotency).
6. **Explicit missed** – create a second habit *Evening read*, then *Mark missed* → MISSED. (A MISSED day can be corrected by a log within 24 h of the day ending: *Log late*; a device event does the same.)
7. **Challenge progress and COMPLETED** – the relay and worker loops project the done day; the challenge page shows participation **Completed** (a *challenge participation* status; occurrences are only ever DONE/MISSED). The leaderboard shows display name, rank and progress only.
8. **Partner connection** – `/integrations` → Connect *HabitLoop Connect*. The **signing secret and key id are shown once**; copy them. Link the connection to *Evening read*.
9. **Authenticated simulated wearable event** – in another terminal (the secret is read from the environment, never printed):

   ```powershell
   $env:HL_SIM_KEY_ID = '<connection / key id shown on the page>'
   $env:HL_SIM_SECRET = '<the signing secret shown once>'
   .\scripts\dev\simulator.ps1 valid -Target 1 -Unit pages      # HTTP 202 from the real ingestion API
   ```
10. **Dynamic dashboard refresh** – leave `/dashboard` open: within seconds of the event the *Evening read* card flips to Done and the status line reads "Device event processing… / Updating analytics… / Updated". No manual reload. (HTTP-level proof: the `/dashboard/pulse` signature changes; tested in `integrations.native.test.ts`. The visual flip needs a browser.)
11. **Analytics** – `/analytics`: completion rate (fraction → %), weighted consistency (already %), streaks, eight-week trend with gaps for weeks without data, timing buckets, cohort (see 12).
12. **A genuine recommendation** – a new account has no history, so the rules correctly answer *insufficient history*. Create legitimate history with the controlled seed (Phase 3F injected-clock mechanism, public Activity API, host clock untouched):

    ```powershell
    $env:HL_DEMO_EMAIL = '<Dana email>'; $env:HL_DEMO_PASSWORD = '<Dana password>'
    .\scripts\dev\seed_history.ps1 -HabitName 'Evening walk'     # 28 days, one log around 18:30; every 9th day missed; + 3 synthetic colleagues
    ```
    The running pipeline delivers the events to Analytics (a few seconds). Then `/recommendations` → *Check for suggestions* on *Evening walk* → **Improve activity timing** (R1: move the window start from 07:00 to 18:00) with the real counts as evidence. The ranking score is labelled as a score, never a probability. Nothing is hard-coded.
13. **Acceptance** – *Accept and update schedule* → the page re-reads the recommendation: **Schedule version 2**, taking effect on the next local midnight; `/activities/<id>` shows *In force (v1)* and *Pending (v2)*.
14. **New schedule version and effective date** – version 2 is created by the Activity Service (source *Suggestion*); the effective instant is the next local midnight of the habit's zone.
15. **Historical preservation** – the 28 closed days and version 1 are unchanged (asserted via the backend in `recommendations.native.test.ts`).
16. *Optional edge cases to show:* stale proposal (edit the schedule manually, then accept → "stale", manual change kept); double-submit; a second user (another tenant) gets "not found" for Dana's habit.

The tenant **cohort** (step 11) appears because the seed adds three synthetic colleagues with closed days this ISO week (minimum three distinct contributors). A tenant below the threshold shows an explanation and **no** values.

## Stop everything

```powershell
.\scripts\dev\stack.ps1 down -StopDatabase
.\scripts\dev\stack.ps1 status                  # confirm nothing is left running
```

## Docker Compose / cloud

The same sequence applies unchanged against the Compose stack or the AWS deployment; the frontend's `HL_SERVICE_URL_*`,
`ORIGIN`, `HOST` and `PORT` variables are the only knobs. The simulator must target the ingestion endpoint of that environment.

The demonstration database `habitloop` is for the walkthrough; automated suites use disposable databases (`stack.ps1 up -Native` for the HTTP suites, a run-scoped database for `test.ps1 -Integration`), so repeated test runs no longer accumulate tenants there. To rehearse the walkthrough without leaving anything behind use `stack.ps1 up -Native` and finish with `stack.ps1 down -DropNative`. The same sequence is executed as one scenario by `frontend/tests/native/walkthrough.native.test.ts`.

The Phase 3F recommendation demonstration (`demo.ps1 recommendation`) drives the event pipeline itself (`events.ps1 once`): run it with the always-on loops stopped (`events.ps1 stop`, `scheduler.ps1 stop`), otherwise the stack's relay competes for the same events and step 6 fails.

## Demonstration recording

A recorded demonstration of the deployed application and its AWS configuration accompanies the submission (it is not stored in this repository). It follows steps 1-15 above on the temporary AWS deployment with synthetic data. The same journey is automated by `frontend/e2e/walkthrough.spec.ts` and passed on a hosted runner against Docker Compose. Frontend hosting on AWS was a Lambda Web Function regional endpoint, not CloudFront/S3 (see [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md)).
