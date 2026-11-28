# Third-party licences (summary, not a legal opinion)

HabitLoop itself has **no licence file yet**; the licence is chosen by the owner before any public release.
Locked dependency trees were inspected from installed package metadata (Phase 6A): Python: about 100 distributions, mostly MIT, BSD, Apache-2.0; `psycopg` and `psycopg-binary` are LGPL-3.0 (used as an unmodified dynamically linked library), `certifi` and the development-only `pathspec` are MPL-2.0. JavaScript (`frontend/node_modules`): MIT, Apache-2.0, BSD, ISC and BlueOak-1.0.0 only. `@axe-core/playwright` (MPL-2.0) is a development dependency used by the accessibility tests. Regenerate this review from `uv.lock` and `frontend/package-lock.json` before publishing.
