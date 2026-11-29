# Third-party licences (summary, not a legal opinion)

HabitLoop itself is released under the MIT licence (see `LICENSE`), chosen by the owner.
Locked dependency trees were inspected from installed package metadata (Phase 6A): Python: about 100 distributions, mostly MIT, BSD, Apache-2.0; `psycopg` and `psycopg-binary` are LGPL-3.0 (used as an unmodified dynamically linked library), `certifi` and the development-only `pathspec` are MPL-2.0. JavaScript (`frontend/node_modules`): MIT, Apache-2.0, BSD, ISC and BlueOak-1.0.0 only. `@axe-core/playwright` (MPL-2.0) is a development dependency used by the accessibility tests. Regenerate this review from `uv.lock` and `frontend/package-lock.json` before publishing.

The review above dates from Phase 6A. Later phases added `PyJWT` (MIT) and `cryptography` (Apache-2.0 or BSD-3-Clause) as declared dependencies of the shared library, and the AWS SDK for Python (`boto3`, Apache-2.0) was already present. The dependency lists were not re-inventoried line by line for the final release; regenerate from `uv.lock` and `frontend/package-lock.json` if a precise bill of materials is required. This is a summary, not legal advice.
