# Frontend (SvelteKit) – architecture and verification status

Phase 4. SvelteKit 2 / Svelte 5 (runes) / TypeScript / Lit 3, `adapter-node`. The frontend is a **same-origin
backend-for-frontend (BFF)**: the browser only talks to the SvelteKit server; SvelteKit server code calls the six
backend APIs. No CORS is configured anywhere and none was added.

> **Verification status (read this first).** Verified: type-check, lint, unit/component tests, a production build,
> and cookie-aware **HTTP-level** tests of the real server routes and form actions against the running native stack
> (`tests/native`). Browser behaviour (visual rendering, Lit hydration, accessibility, JavaScript-enabled behaviour, responsive layout, JavaScript-disabled forms) is covered by the Playwright specs in `frontend/e2e`, which passed 21 of 21 on a GitHub-hosted runner against Docker Compose. They were not run against the AWS deployment, and nothing was browser-tested on the developer laptop by automation.

## 1. Request flow

```
browser ──HTML/forms/fetch──▶ SvelteKit server (hooks.server.ts) ──Bearer──▶ six services (127.0.0.1:8001-8006)
                              │  session cookie (HttpOnly)            tenant/user identity comes from the token only
                              └─ $lib/server/backend.ts (fixed, typed calls; not a proxy)
```

* **Not a proxy.** `src/lib/server/backend.ts` is the only gateway. Every operation is a fixed typed call to a fixed
  service and path template; browsers never supply a URL, host, service or path. Identifiers interpolated into paths must
  be UUIDs (a malformed id is refused as `404` before any request). The frontend never sends tenant or user ids.
* Service base URLs are server-side configuration (`HL_SERVICE_URL_<SLUG>`, default `http://127.0.0.1:<port>`).
* Same-origin endpoints that are not pages: `GET /dashboard/pulse` (change detector, fixed query set) and
  `GET /integrations/events` (event status). Both are read-only, parameterless and authenticated.

## 2. Authentication and session

* Login/registration use the User Service (`POST /auth/login`, `/auth/register`: new tenant or single-use invitation).
* The 15-minute ES256 access token is stored **only** in the `hl_session` cookie: `HttpOnly`, `SameSite=Lax`, `Path=/`,
  `Max-Age` ≤ 900, `Secure` for HTTPS, behind `X-Forwarded-Proto: https`, and for any non-loopback host. Plain-`http`
  loopback (`127.0.0.1`/`localhost`) is the documented local-development exception (non-Secure). The token is never put
  in page data, `localStorage` or `sessionStorage`, never logged, and never reaches browser JavaScript.
* `hooks.server.ts` resolves the cookie into `event.locals.session` and **enforces authentication for every route in the
  `(app)` group, including form actions and `+server` endpoints** (a layout `load` guard would not protect actions).
  Actions re-check with `requireSession`. Anonymous page requests get `303 /login?reason=required&next=<path>`;
  anonymous `Accept: application/json` GETs (pollers) get `401` JSON; expired/garbled cookies are cleared and the user
  is told the session expired (`reason=expired`). A `401` from any backend call ends the session the same way.
* No refresh tokens (backend limitation): after 15 minutes the user signs in again and returns to `next` (same-site
  relative paths only; open redirects are rejected).
* Logout is a `POST /logout` (CSRF origin-checked); a `GET` never signs anyone out.
* CSRF: SvelteKit's built-in `Origin` check (default on). Cross-origin and origin-less form posts return `403`.
* Dynamic responses are `Cache-Control: no-store` with `Vary: Cookie`; security headers and a strict CSP
  (`default-src 'self'`, nonce'd scripts, `frame-ancestors 'none'`, `form-action 'self'`) are set. Only the public landing page
  (`/`) is prerendered: it is static, personalised-data-free, and (in the planned hybrid deployment) comes from S3/CloudFront;
  prerendered files bypass hooks, so their security headers must be added by a CloudFront response-headers policy (cloud task).
  The unresolved CloudFront/Lambda origin-authentication and POST-routing question remains a **cloud deployment gate**.

## 3. Route inventory

| Route | Purpose | Genuine form actions |
|---|---|---|
| `/` (prerendered) | public landing | – |
| `/login`, `/register` | sign in; register (new tenant or invitation; `?invite=` prefills) | `default` |
| `/logout` | sign out | `default` (POST) |
| `/onboarding` | welcome checklist, first habit | `create` |
| `/dashboard` | today's occurrences, streaks, trends, challenges, suggestions, live refresh | `log`, `missed` |
| `/dashboard/pulse` | change detector (JSON) | – |
| `/activities`, `/activities/new` | list, create | `create` |
| `/activities/[id]` | detail, schedule versions (in force + pending), recent days, logs | `log`, `missed`, `update`, `schedule`, `archive` |
| `/challenges` | feed (scope filter), communities | `createCommunity`, `joinCommunity`, `leaveCommunity` |
| `/challenges/new`, `/challenges/[id]` | create; detail, progress, leaderboard | `default`; `join`, `leave`, `cancel`, `invite` |
| `/invitations` | challenge invitations | `accept`, `decline` |
| `/integrations` (+ `/integrations/events`) | partner connection, habit linking, event history | `connect`, `link`, `disconnect` |
| `/analytics` | rates, consistency, streaks, 8-week trend, timing, cohort, challenge progress | – |
| `/recommendations` | generate, present, accept, dismiss, history | `generate`, `accept`, `dismiss` |
| `/profile` | account, organisation; administrator: invitations and members | `invite` |
| `/status` | backend readiness (authenticated) | – |

Required forms: **create activity/habit** (`/activities/new?/create`, `/onboarding?/create`), **accept challenge
invitation** (`/invitations?/accept`), **link external integration** (`/integrations?/link`). Every form is a normal
`<form method="POST">` handled by a SvelteKit server action; `use:enhance` (with `SubmitState`) only adds progressive
enhancement. Server-side validation (`src/lib/validation/forms.ts`), field-level errors, safe error mapping
(`src/lib/api/errors.ts`), and Post/Redirect/Get after success (except where a one-time secret must be shown).

## 4. Lit components (all four used by real pages)

| Component | Used by | Notes |
|---|---|---|
| `<hl-activity-summary>` | dashboard, activity detail (via `OccurrenceCard.svelte`) | status DONE/OPEN/MISSED, progress bar (`role=progressbar`), correction hint, `slot="actions"`, `hl-activity-toggle` event |
| `<hl-challenge-card>` | dashboard, challenge feed | phase/visibility/participation (`COMPLETED` is a *participation* status), progress, `hl-challenge-open` |
| `<hl-partner-tile>` | integrations | connection state, linked habit, last event status, `hl-partner-toggle` |
| `<hl-analytics-chart>` | dashboard, analytics | accessible SVG bars, **null = gap (never zero)**, summary text, data table, `hl-point-select` |

Integration contract (`src/lib/components/lit-base.ts`): scalar values travel as attributes, complex values as JSON
strings (components accept either); the real server-handled `<form>` stays in the Svelte page and is slotted
(`slot="actions"`), so form actions keep working; before registration (SSR / no JavaScript) the element's light-DOM
children are a semantic fallback that is not slotted once the element upgrades. Registration happens in the browser only
(`onMount` → `components/register.ts`; each file also guards `customElements`). Event listeners use the `use:listen`
action (`lit-events.ts`). **Hydration without mismatch was reasoned about and unit-tested in jsdom, not observed in a browser.**

## 5. Rune-based state (Svelte 5)

| File | Runes | Purpose |
|---|---|---|
| `state/poller.svelte.ts` | `$state` | bounded, cancellable, visibility-aware polling with backoff; fast window after an action |
| `state/dashboard.svelte.ts` | `$state`, `$derived` | refresh coordination: `awaiting`, `pendingEvents`, derived `phase`/`message`, filter |
| `state/submit.svelte.ts` | `$state`, `$derived` | pending submission, blocks duplicate submits |
| `state/challenge-filters.svelte.ts` | `$state`, `$derived` | feed search/phase filter |
| `state/ui.svelte.ts` | `$state`, `$derived` | theme and mobile menu |
| `routes/(app)/dashboard/+page.svelte` | `$state` (via class), `$derived`, `$effect` | starts/stops polling with the page; re-seeds the baseline on each server snapshot |
| `routes/+layout.svelte`, `(app)/+layout.svelte` | `$effect` | theme attribute; close menu on navigation |
| `components/TimezoneField.svelte`, `ScheduleFields.svelte`, `register/+page.svelte` | `$state`, `$derived` | browser time-zone suggestion; schedule form mode; register mode |

Authoritative business state stays in the backend; rune state holds no tokens and no business data.

## 6. Dashboard refresh

Activity is authoritative and read directly (today's occurrences incl. OPEN; yesterday's MISSED days still correctable).
Analytics (closed occurrences only), Challenge progress and Recommendations are eventually consistent projections.

* **After a manual log/mark-missed:** the form action redirects (PRG); the load re-reads Activity (immediately correct),
  and `expectUpdate()` starts a bounded fast poll until the projections change.
* **After an external device event:** the dashboard polls `GET /dashboard/pulse` (a signature of today's occurrences, the Analytics
  projection version, challenge progress and pending/processed integration events). Interval 2 s for ≤ 45 s after an action/observed
  change, then 15 s; failures back off exponentially (cap 60 s); one request in flight; aborted on leave; paused while the tab is hidden;
  a 401 stops polling and goes to sign-in. When the server-computed signature differs, the page `invalidate`s and reloads its data.
  Nothing displayed ever changes unless the backend reported it.

## 7. Recommendations

`confidence` is a **ranking score** (may exceed 1): shown only as "ranking score x.xx (not a probability)", never as a percentage. The UI shows the
backend `explanation` and real `evidence`, the observation window, the before/after schedule diff and the effective-date rule. Acceptance is claimed
only after the backend confirms: the action redirects to `/recommendations?accepted=<id>` and the page **re-reads** the recommendation detail to show
the accepted schedule version and `effective_from`. `409 STALE_RECOMMENDATION` is explained ("check again"); `503` offers a retry of the **same**
request (status may read `ACCEPTING`, Dismiss hidden); repeated accepts are idempotent (`replayed`).

## 8. Tests

| Layer | Command | Notes |
|---|---|---|
| Types | `frontend.ps1 check` | `svelte-check`, 0 errors |
| Lint/format | `frontend.ps1 lint` | ESLint + Prettier |
| Unit/component | `frontend.ps1 test` | Vitest + jsdom (Lit components, rune state, validation, session, API mapping, polling) |
| Form-action smoke (no backend) | `frontend.ps1 verify` | spawns the built server |
| **Native HTTP** | `frontend.ps1 native` | real server + real services; needs `stack.ps1 up` |
| Browser | `npm run test:e2e` | executed in CI against Docker Compose (21 of 21 passed on a hosted runner) |

The native suite uses a cookie-aware HTTP client that submits forms exactly as a browser does **with JavaScript disabled**
(urlencoded POST, `Origin`, `Accept: text/html`). That proves server-side behaviour; it is **not** a real browser run.

## 9. Known frontend limitations

* Public challenge leaderboards show an **alias that the Challenge Service derives from the participant's display name** at join time (see
  the Challenge Service docs); a real name can therefore be public. The frontend adds nothing else about other participants.
* Non-administrators cannot list tenant members, so they paste an invitee user id when inviting to a private challenge.
* No invitation revocation, no sent-invitation list, no password reset, no email, no refresh tokens (backend).
* Polling is bounded but still polling; there is no server push.
* The idempotency key for manual logs is per page render: logging the same habit twice from one unreloaded page is treated as one log.
