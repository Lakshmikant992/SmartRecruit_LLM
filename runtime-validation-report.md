# Runtime Validation Report

**Generated**: 2026-12-09T18:41:01+05:30
**Target**: `SmartRecruit_LLM`
**Application type**: Flask/Jinja server-rendered web application

## Summary

| Step | Status | Exit code | Details |
|---|---|---:|---|
| Startup | PASS | 0 | `python tests/e2e_server.py`; `/healthz` returned 200 using disposable SQLite |
| Backend regression tests | PASS | 0 | 26 tests passed with `python -m unittest discover -s tests -v` |
| Browser E2E | PASS | 0 | 4 Playwright journeys passed; no browser console/page errors |
| GET endpoint smoke | PASS | 0 | 58 registered GET rules probed; 0 server errors |
| Migrations and SQL health | PASS | 0 | Fresh SQLite upgraded to `0002_assignment_foreign_keys`; schema, FKs, read/write, and reconnect probes passed |
| npm audit | PASS | 0 | 0 vulnerabilities reported |
| Python environment consistency | NEEDS ATTENTION | 1 | Global Python environment has unrelated installed-package conflicts (details below) |

**Overall**: NEEDS_SIGNOFF — executed local app, SQL, and browser checks passed; Docker/PostgreSQL, MongoDB, external AI/email integrations, and some non-GET API operations remain unverified.

## Environment and infrastructure

- Python: 3.11.9
- Node.js: v25.9.0
- Playwright: 1.65.2; Chromium installed and used headlessly
- Docker: unavailable. `docker info` could not connect to `npipe:////./pipe/dockerDesktopLinuxEngine` because the Docker Desktop engine pipe was not present. Used the documented SQLite fallback; PostgreSQL fidelity is therefore unverified.
- The repository runs Flask with server-rendered Jinja templates, not FastAPI + React. There is no separate frontend production build to run.
- Tests and health checks used temporary SQLite files and temporary upload locations; the existing `instance/site.db` was not used or modified.

## Test evidence

### Critical journeys

1. Admin: invalid login rejection, successful login, user creation, reload/read-back, logout, and protected-route redirect.
2. Recruiter: invalid login rejection, successful login, job creation and manager assignment, edit, and reload/read-back.
3. Hiring manager: invalid login rejection, successful login, assigned-job/applicant visibility, cross-manager data isolation, and recruiter-route denial.
4. Candidate: invalid login rejection, successful login, search/filter, resume upload, application submission, reload/read-back, and denial when requesting another candidate's application (403).
5. Candidate applications page checked at a 390px mobile viewport for horizontal overflow.

All four browser tests passed. The login page's static background asset returned 404 during the first browser run because `logcss.css` used a path that resolved outside Flask's `/static/` directory. Updated it to a stylesheet-relative URL; subsequent requests to `/static/images/background.jpg` returned 200.

### HTTP route smoke

All 58 registered GET route rules were exercised against isolated role fixtures: 36 returned 200, 12 returned expected role/auth redirects (302), and 10 returned 404 because the smoke fixtures intentionally lacked the specific file, feedback ticket, resume, or interview/report record requested. There were **0 5xx responses**. The GET smoke does not constitute exhaustive testing of all POST/PATCH/DELETE operations; those are covered selectively by the unit and browser journeys.

### Database and migrations

- Fresh disposable SQLite database upgraded successfully to `0002_assignment_foreign_keys` (head).
- Health check after migration: SQL connection `ok`, foreign keys enabled, no missing tables or foreign keys, temporary read/write probe `ok`, pool reconnect probe `ok`.
- Overall database health was `partial` because optional MongoDB was not configured in development; MongoDB and Neon PostgreSQL were not contacted.

## Issues and limitations

| Area | Finding | Outcome |
|---|---|---|
| Static asset | Sign-in background requested `/images/background.jpg` and returned 404 | Fixed in `app/static/logcss.css`; browser check now sees 200 |
| Python package environment | `pip check` exits 1 because globally installed `flask-jwt-extended` requires Flask `<3.0`, and globally installed Streamlit requires older Pillow plus newer `python-multipart` and Starlette versions. These packages are not declared in this project's `requirements.txt` and are not imported by the repository. | Left the shared Python environment unchanged; a clean project-only environment is recommended for deployment validation |
| PostgreSQL / Neon | Docker daemon unavailable; Neon credentials/connectivity not verified | SQLite migration and health checks passed; PostgreSQL deployment remains unverified |
| MongoDB | `MONGO_URI` not configured for this run | Health correctly reports optional MongoDB as not configured in development |
| AI services | No Hugging Face API token configured | Resume upload and local lexical matching path were exercised; external AI generation/evaluation was not claimed or verified |
| Email | SMTP not configured | Email delivery was not tested against a real SMTP server |
| Coverage | GET route surface smoke-tested; not every mutation endpoint, interview flow, dashboard control, theme, tablet layout, or performance/load threshold was exercised | Additional feature-specific and production-service tests remain needed |

No production database was modified. `.env` remains ignored and untracked; only `.env.example` is tracked.
