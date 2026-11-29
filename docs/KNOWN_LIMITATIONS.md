# Known limitations and deferred validation

## Current status and disclosures (supersedes older notes below where they conflict)

* **CloudFront verification blocker (mandatory requirement outstanding).** AWS refuses to create CloudFront distributions in the personal account until it is verified through an AWS Support case. The deployed frontend therefore uses the AWS-managed regional HTTPS endpoint of a Lambda Web Function (`frontend_mode = "direct"`). **A regional endpoint is not a CDN**: no edge caching, no global distribution, no WAF association. The CloudFront mode remains in Terraform and is restored by changing one variable once the account is verified. Prerendered-page security headers are then provided by the application, not by a CDN policy.
* **Deployed and validated (temporary):** the stack ran in AWS us-east-1 for a seven-day review window; 39 cloud checks (HTTP/API/form POST, signed wearable event, EventBridge, Lambda, SQS, DynamoDB, tenant isolation) and a genuine R1 recommendation flow passed. This was **not** a browser test of the deployed system; browser tests ran on Docker Compose on a hosted runner (21 of 21).
* Not verified in AWS: deliberate failure injection (retries, DLQ behaviour were configured per documentation; one real redrive occurred and was fixed), Web Function pricing, load and autoscaling under load, penetration testing. No WAF and no per-IP rate limiting (the endpoint has a rate ceiling of 100 requests per second).
* Terraform plans and applies were run against the real account; the older statements below that say "no AWS call was made", "nothing is deployed" or "not validated" describe earlier phases.
* **Monitoring (audited and extended 2026-11-29):** alarms now cover latency, API failures, authentication failures, queue age and depth, DLQs, Lambda errors, RDS CPU and unexpected ECS task failure (see [OBSERVABILITY.md](OBSERVABILITY.md)). The SNS e-mail subscription is confirmed and the notification-channel and alarm-action paths were tested with two controlled tests; end-to-end CloudWatch to SNS to personal inbox delivery was verified through the controlled test (the owner confirmed receipt of the channel-test and ALARM e-mails; receipt of the OK recovery e-mail is unconfirmed), a real alarm firing was not provoked and there is no container restart counter. The S3 frontend bucket is empty (static assets are served by the Web Function, so S3 static hosting is NOT demonstrated). RDS is Single-AZ with a 1-day backup. Traffic from the ALB to the tasks is plain HTTP inside the VPC (TLS terminates at the ALB). The frontend has no WAF. The ALB reachability console warning is present; its cause is unconfirmed while the tested paths work.
* The repository is licensed MIT (`LICENSE`).


## Not implemented (by design in this phase)
* Product features beyond the six backend services and the Phase 4 frontend (all implemented locally); see FRONTEND.md for what the frontend does and does not verify.
  Tenant isolation is demonstrated for User, Activity, Challenge, Integration, Analytics and Recommendation data (Recommendation: forced RLS on tenant AND user, tested as the runtime role).
* Recommendation Service gaps: not validated on AWS; R3 is effectively "add the last missing weekday" (six DONE in seven days needs a six-day schedule); staleness of a listed ACTIVE proposal is
  detected lazily (generate/accept), there is no event consumer or scheduler; recovery of an ambiguous acceptance needs the user's authenticated retry (no stored credentials, no background
  reconciler); evidence is a snapshot (validity = source schedule version + 14 days); events older than the Phase 3E contract need an operator rebuild (reported as DATA_INCOMPLETE); the wearable path
  is exercised by the native demo, not by a Recommendation integration test; cohort minimum size 3 is a disclosure heuristic, not an anonymity guarantee.
* The EventBridge/Lambda/SQS pipeline in AWS. The outbox relays and the Lambda handler run only **locally** (Postgres inbox, in-process handler,
  JSON-lines consumer file); the EventBridge adapter is application code tested with SDK stubs and an in-process emulator. Nothing proves EventBridge,
  SQS, Lambda, retries, DLQs, IAM, RDS IAM authentication or VPC behaviour. The default EventBridge target retry numbers and Lambda
  async-invocation retry behaviour were not re-verified from official documentation in this session.
* Challenge Service gaps by design: lifecycle events exist only as outbox rows delivered to a local file (no Analytics consumer yet); no habit re-link after joining;
  no rejoin after leaving; the participant's time zone is snapshotted at join, so a later zone change of the habit does not move
  the freeze instant; the challenge `phase` is indicative (UTC date); invitations are bound to a user id, not an e-mail address,
  and only for the owning tenant; no community-scoped challenge visibility; no pagination beyond a limit of 100;
  finalisation uses the Activity **delivery watermark** (exact for committed rows; a transaction that has begun but not yet written holds no id and
  is a documented residual race handled by reconciliation); under constant overlapping write load finalisation is delayed, never early; a dead-lettered
  event inside a participation's window blocks its finalisation until an operator replays it.
* The Activity events consumed by Challenge must keep `occurred_at` equal to the state-change commit time; Challenge relies on it
  for freeze eligibility.
* Integration Service gaps by design: one simulated partner (`habitloop-connect`, one metric `activity.recorded`); no signing-secret rotation endpoint
  (`key_version` exists), no per-IP rate limiting, no pagination beyond a limit of 100; operator replay is a CLI using the worker role, not an authorised
  admin API; the connection snapshot of the habit's unit/target is not refreshed when the habit changes; one active connection per partner and user.
* The worker and relay are single processes without leader election; concurrent instances are safe (row locks, idempotent inbox) but
  not load-balanced.
* Activity Service gaps by design: the scheduled occurrence job exists only as a local stand-in
  (`hl_activity.maintenance`, `scheduler.ps1`), not as a deployed Lambda; the maintenance functions are
  executable only by the dedicated `svc_scheduler` role since Phase 3C; integration-sourced logs (`source = INTEGRATION`) are modelled but have
  no endpoint; no habit deletion and no target change after creation; habits and occurrences are not
  paginated beyond date ranges; the horizon is a fixed 14 days; a schedule edit that changes the time
  zone can leave a gap of under a day with no occurrence; habits are private to their owner (no
  coach/administrator view); quantities are recorded but credit is binary.
* Activity trust boundary: row-level security and the function API limit bugs and injection; a party
  holding the `svc_activity` credentials can set any tenant context.
* Real DynamoDB/SQS: the projection, queue and consumer run only against a local emulator (moto). Unverified there: TTL expiry, throttling and capacity, transaction conflict timing, GSI
  propagation, SQS visibility/redrive and IAM. DynamoDB has no row-level security: analytics isolation is application logic plus key construction (a compromised service credential could read any partition).
* Analytics gaps by design: only closed occurrences are projected (OPEN days emit no event, so there is no 'today's open occurrences' view); no aliases or names in analytics (not in any event: cohort top streaks are
  anonymous ranks, challenge leaderboards rank + progress); tenant cohorts only (communities are not in the events); minimum cohort size 3 is an assumption; facts have no TTL/retention policy; summaries refresh on read or by
  the operator sweep (no scheduler yet); the habit's current time zone follows the latest effective schedule version; events written before the Phase 3E contract extension lack the schedule version/zone and need a
  rebuild; a rebuilt Challenge `entity_version` can exceed the last live one (identical values).
* Frontend (Phase 4): implemented and verified at unit and HTTP level only. **Not verified in a browser:** rendering, Lit hydration, accessibility, responsive layout, JavaScript-enabled behaviour and
  the JavaScript-disabled behaviour in a real browser (Playwright specs written, never executed). Sessions are server-managed HttpOnly cookies carrying the 15-minute access token (no refresh tokens: users sign in again). Challenge leaderboard aliases
  are the Challenge Service's snapshot of the display name. See docs/FRONTEND.md section 9.
* User Service gaps by design: no refresh tokens (access tokens last 15 minutes), no email
  verification, password reset, invitation revocation, member deactivation or role-change endpoints,
  no per-IP rate limiting (only per-account lockout), and no tenant-rename/profile-update endpoints.
  Invitation links are shared manually by the administrator (no email delivery).
* Argon2 parameters are the library defaults (64 MiB, t=3, p=4); they must be tuned for the 0.25 vCPU
  production task size.
* Infrastructure as code and any AWS deployment.

## Validation status of containers, browser tests and CI (updated for submission)
* **Docker builds and Docker Compose runtime.** Built and run on a GitHub-hosted Linux runner (manual workflow `compose-e2e.yml`); never run on the developer laptop, which has no container runtime.
* **Playwright end-to-end tests.** 21 of 21 passed on the hosted runner against Docker Compose. They were not run against the AWS deployment.
* **CI.** One manual-only (`workflow_dispatch`) workflow exists; there is no automatic CI on push.

## Behaviours to be aware of
* A schedule edit removes old-zone OPEN days that would overlap the new first day. An OPEN occurrence that
  already has a log is never removed, so such an edit could be refused by the overlap trigger and surface
  as a dependency error. That needs a log on a not-yet-closed future day, which the logging rules do not
  normally allow.
* Prerendered pages are served as static files and bypass `hooks.server.ts`; in the planned hybrid
  deployment their security headers must come from the CDN's response-headers policy.
* SvelteKit content-negotiates form-action responses: a client sending `Accept: */*` receives JSON,
  browsers (and no-JavaScript form posts) receive the page.
* `node_modules` and the Python virtual environment live outside the repository on purpose; a plain
  `npm install` inside `frontend/` would recreate `node_modules` inside the working tree - use
  `scripts/dev/frontend.ps1 install`.
* One full-suite integration run failed once without a reproducible cause immediately after a
  test-fixture fix (a later run and three consecutive repeats passed).

## Added in Phase 5

* **Cohort privacy is a heuristic.** Tenant-only cohort, minimum size 3 (`HL_MIN_COHORT_SIZE`, an assumption not yet approved by the product owner): with three members, one member who colluded with another can infer the third member's value. Raising the default is a one-line change; do not lower it.
* **Display names are public aliases** on public challenges (user-controlled, 2-30 characters, `@` not allowed). Users are told before joining; there is no separate alias.
* No per-IP rate limiting; account existence is observable at registration; no access-token revocation within the 15-minute lifetime; the session cookie has no `__Host-` prefix; the local gateway exposes `/docs`. Throttling and header policy belong to the cloud edge (WAF/CloudFront).
* Partner signing secrets are derived from one master key (HMAC of connection id and key version); nothing is stored per connection, so one-time display is a policy, and the master key must be held in a secrets manager in the cloud.
* The six failures seen once in Phase 4 were never identified (see the Phase 5 report); they did not recur after test isolation, but the cause is unproven.
* Two stacks cannot run at once (fixed ports and pid files). `stack.ps1 up -Native` and the demonstration stack are mutually exclusive.

## Phase 6A (container and CI readiness, static only)

* The Compose stack now also defines the migration job, the emulator-init job, the five pipeline loops and the occurrence scheduler, with explicit processing intervals (`HL_PIPELINE_INTERVAL`, `HL_SCHEDULER_INTERVAL`) and health-gated start order. **At that stage it had not yet been built or run (later validated on a hosted runner, see DOCKER_COMPOSE.md)**: `tests/test_compose_static.py` proves internal consistency (role passwords vs `bootstrap.sql`, URLs vs the service registry, public key only on verifying services, loopback ports, no real AWS endpoints), not that containers start.
* `.github/workflows/compose-e2e.yml` has a manual trigger only (`workflow_dispatch`). It ran successfully on a hosted runner (21 of 21 Playwright tests, including axe accessibility checks, against Docker Compose); it was not run against the AWS deployment and the Compose stack was never run on the developer laptop.
* The injected-clock seeder (`scripts/dev/seed_history.py`) runs on Linux (role passwords from `HL_PW_*`, host from `HL_PG_HOST`); with Compose the scheduler container must be stopped around it (the Playwright helper does this when `HL_COMPOSE_FILE` is set).
* (Resolved) The repository is licensed MIT. `psycopg` is LGPL-3.0 (dynamic use), `certifi` MPL-2.0.
* Cohort privacy rules are final (tenant-only, minimum three distinct users, insufficient-data below it, no filters, private habits owner-only); the collusion caveat with a minimum of three remains accepted and documented.

## Phase 6C (hosted runner results)
* The Compose stack was built and started on a GitHub-hosted Linux runner and 16 of 19 Playwright tests passed in the final run (three failed for test-side reasons and were fixed afterwards without a re-run). The live wearable-triggered dashboard refresh, the browser recommendation flow and challenge completion in the browser have **not** been verified; their server side is covered by the HTTP suites.
* Text typed into a server-rendered form before hydration finishes can be cleared (observed on the register form). The root layout sets `html[data-hydrated]` and the browser tests wait for it; the underlying behaviour is not fixed.
* Automated accessibility (axe-core, WCAG 2.x A/AA): one serious issue (chart bar names on `/analytics`) is not confirmed fixed. This is not a manual accessibility audit.

## Phase 6C completion (hosted runner, attempts 5 and 6)
* Fixed since the first Phase 6C note: text typed before hydration is no longer erased (server-rendered values, `src/lib/hydration.ts`), and the dashboard no longer crashes its own client code (poller effect loop). Radio and checkbox `checked` bindings are not covered by the hydration fix.
* Verified in a real browser on a hosted runner: Docker/Compose runtime, the three JavaScript-disabled forms, the four Lit components, automated axe-core checks (no serious or critical findings on ten screens; automated only, not a manual audit), responsive layouts, challenge completion and the live wearable-triggered dashboard update without reload.
* Not verified in a browser: the personalised timing (R1) recommendation, its acceptance, and the new schedule version with its effective date. The run stopped at a test-helper bug that is fixed but was not re-run. The Linux branch of the history seeder has never executed. Stale-recommendation behaviour is covered only at HTTP level.

## Phase 6C final result and Phase 7 preparation
* The complete browser walkthrough passed on a GitHub-hosted runner against the Compose stack (21 of 21 Playwright tests, including the Linux history seeding, the genuine R1 recommendation, its acceptance as schedule version 2 effective at the next local midnight, and the idempotent read-back). Passing commit: `d60bce0`; later commits (RDS IAM-auth hook, origin-verify guard, Terraform, documentation) have not been run in CI.
* Terraform under `infra/terraform` was applied to a personal AWS account for a temporary deployment (see [AWS_DEPLOYED_ARCHITECTURE.md](AWS_DEPLOYED_ARCHITECTURE.md)). The CloudFront/S3 hosting variant (`frontend_mode = "cloudfront"`) was never deployed or tested because AWS required account verification; the CloudFront origin-verify guard is unit-tested only.

## AWS readiness (Phase 8 preparation)
* Terraform passes `fmt` and `validate` offline; no plan, apply or AWS call has happened, and nothing is deployed. Free-plan eligibility (Fargate, NAT, CodeBuild, Lambda Web Functions), Web Function pricing, the CloudFront form-POST round trip, the pinned-CA call from Lambda to the ALB, IAM-token database logins and the RDS bootstrap are unverified (see docs/AWS_DEPLOYMENT.md, smoke tests).
* The startup guard now allows `HL_ENV=aws` only with the explicit `HL_ALLOW_AWS_RUNTIME=1`; local runs are unchanged. The commits after `d60bce0` have not been run in hosted CI (the seven attempts are used).
