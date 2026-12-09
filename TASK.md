# TASK — review follow-up

State file for the code review started 2026-12-09. Update it when items are done.

## Current goal

Work through the review findings in order of impact. Batch 1 ("broken now") is
fixed on branch `fix/broken-flows`, rebased onto `origin/main` and verified in a
throwaway Docker stack.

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

Logic
- [ ] Expiry dates (column, form, badges, sort/filter); decide packs vs one row per name.
- [ ] Link resolution task calls `.get()` inside a task and saves nothing
      (`backend/app/tasks/external_links.py`). Re-checked.
- [ ] Stale leaflet link when re-selecting a registry entry (`AddMedicationDialog.tsx`).
- [ ] Member endpoints use `invited_at` (column is `joined_at`) → 500. Re-checked.
- [ ] Return the user's role with each household; hide edit actions for viewers.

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
