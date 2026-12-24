# TASK — review follow-up

State file for the code review started 2026-12-09. Update it when items are done.

## Current goal

Work through the review findings in order of impact. Batches 1–3 reach `main`
through pull requests #2 (`fix/broken-flows`), #3 (`fix/security-hardening`)
and #4 (`fix/medication-links`), merged in that order on 2026-12-09, followed by
#5 (`docs/function-comments`), which adds a comment to every function those
three changed. Next work starts from the "Next steps" list below.

Before updating a deployment to this `main`: set a real `SECRET_KEY` in
`backend/.env`, or the backend will not start (see batch 2, item 1).

Note: the review was done on a local `main` that was 17 commits behind
`origin/main` (the barcode-scanning work). The items below were re-checked
against `origin/main` on 2026-12-09; anything not listed as re-checked may be
out of date.

## Done (batch 1, branch `fix/broken-flows`)

1. Sign-up logs the new user in (`frontend/src/hooks/AuthProvider.tsx`).
2. Token refresh works end to end: backend reads `refresh_token` from the JSON
   body; client refreshes for every non-auth request, keeps the rotated token,
   runs one refresh at a time, and signs out only when the server rejects the
   session (`backend/.../endpoints/auth.py`, `frontend/src/lib/api.ts`,
   `AuthProvider.tsx`).
3. No more white screen: icon import no longer shadows `Error`, top-level
   `ErrorBoundary`, `getApiErrorMessage` for 422 details (also in the scan
   dialog), whole-number quantity.
4. Medication list loads every page (limit 100 + cursor).
5. Price lookups run in threads with a 25 s limit per store and a 10-minute
   cache; `apteka.py` requests have timeouts.

Already fixed on `origin/main` before this branch: negative decrement amounts,
the empty Alembic migration file, the frontend lockfile, CI.

## Done (batch 2, branch `fix/security-hardening`)

1. The backend, the worker and Alembic do not start without a real
   `SECRET_KEY`; `setup.sh` writes `backend/.env` with a random one.
   **Before upgrading a deployment, set `SECRET_KEY` in `backend/.env`** (for
   example the output of `openssl rand -hex 32`).
2. Instruction URLs: one check (`trusted_instruction_url` in
   `services/mht_parser.py`) for both endpoints and for the download itself:
   http/https, exact registry host, default port, no credentials. Redirects are
   followed by hand, at most three, each through the same check. This also
   makes registry instructions load: every registry link is `http://` and is
   answered with a redirect to `https://`, which was not followed before.
3. The instruction viewer sanitises the HTML with DOMPurify.
4. Tokens carry a `type` claim; an access token is not accepted as a refresh
   token or the other way round. Sessions from before the change end once.
   Sign-up needs a password of 6+ characters on the server too.
5. The tag stub routes are removed (nothing called them).
6. `tests/test_hardening.py` covers 1, 2, 4 and 5 without a database; CI runs it.

## Done (batch 3, branch `fix/medication-links`)

1. A create request must send http/https URLs in `drlz_link`,
   `drlz_instruction_link` and `tabletki_link` (422 otherwise). They are stored
   in normalised form, which always starts with the scheme. The instruction
   link must also pass `trusted_instruction_url`: the viewer downloads only
   from those hosts, and every instruction link in the registry file passes.
   An update cannot set the three fields.
2. A stored value that fails the same checks is answered as `null` (list,
   single medication, barcode lookup, quantity changes) and logged with the
   medication id. The stored value is not changed.
3. The generated tabletki.ua search link goes through the same check; a name
   too long for a URL gets no link.
4. `tests/test_medication_links.py` covers 1–3 without a database; CI runs it.

## Proposed, not confirmed by the user

- Keep Celery + Redis (expiry reminders will need a scheduler); fix the task
  instead of removing the worker.

## Working rules

- Run `git fetch` and compare with `origin/main` before reviewing or fixing.
- Verify in an isolated compose project (`-p homeaid_verify`, port 8090), never
  under the default project name, so a real database volume is never attached.

## Next steps (ranked)

Hardening
- [ ] Items are kept in `TASK.local.md` (untracked), not in this public repo.

Ops (found while verifying)
- [ ] Backend dies at startup if Postgres is not ready yet, and `--reload` keeps
      the container "Up", so it never restarts. Add a healthcheck +
      `depends_on: condition: service_healthy`, or retry in `init_db`.
- [ ] nginx caches the backend IP; after a backend restart it returns 502 until
      nginx restarts. Use a `resolver` + variable upstream.
- [ ] Production build: static frontend behind nginx, no `--reload`; `make prod`
      points at a missing compose file.
- [ ] Adding a medication fails when nginx is published on a port other than
      80: the dialog posts to `/medications/`, the backend redirects to the
      path without the slash, and the redirect has no port because nginx
      passes `Host $host`. Post to the path without the slash, or pass
      `$http_host`.

Logic
- [ ] Expiry dates (column, form, badges, sort/filter); decide packs vs one row per name.
- [ ] Link resolution task calls `.get()` inside a task and saves nothing
      (`backend/app/tasks/external_links.py`). Re-checked. When it is repaired,
      pass the links it writes through `http_link` / `instruction_link`
      (`schemas/medication.py`), as the create request does.
- [ ] Stale leaflet link when re-selecting a registry entry (`AddMedicationDialog.tsx`).
- [ ] Member endpoints use `invited_at` (column is `joined_at`) → 500. Re-checked.
- [ ] Return the user's role with each household; hide edit actions for viewers.
- [ ] Show PDF leaflets: 486 of the 13,624 instruction links in the registry
      file are PDFs, and the viewer reads only MHT.

UI/UX
- [ ] Map browser `uk` to the `ua` resource; move hardcoded strings to `t()`.
- [ ] Toasts, per-card pending state, named delete confirm.
- [ ] Auto-select the household; error state for the households request.
- [ ] MUI 7 `Grid size=…`, palette tints.
- [ ] Login page dead buttons, mobile sizes.

Code
- [ ] PostCSS/ESLint config, remove `@ts-nocheck`.
- [ ] `make test` cannot see `tests/` (CI runs the barcode tests directly).
- [ ] Remove dead files and unused packages.

## Done (sign-out and instruction parser, 2026-12-25)

1. Signing out ends every token of the user, on all devices. `users.token_version`
   goes into each token, `POST /auth/logout` raises it, and a token with an older
   version is refused. Tokens from before this change count as version 0, so the
   update signs nobody out.
2. The start-up code adds the column to an existing database; Alembic revision
   `c4e8a1f02b67` does the same.
3. Instruction files are parsed in a worker thread, so a large one no longer
   holds up other requests.
4. HTML parts that are plain 8-bit text keep characters such as µ, ° and ±.
5. `tests/test_sign_out.py` (needs a database) covers 1 and 2,
   `tests/test_instruction_parser.py` covers 3 and 4; CI runs both.
