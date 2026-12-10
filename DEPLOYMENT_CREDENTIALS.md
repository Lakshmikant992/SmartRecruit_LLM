# RucRut Deployment Credentials

## Deployment status

- Local website URL: `http://127.0.0.1:5000`
- Deployed website URL: **Not yet deployed from this workspace**
- Database: local SQLite is verified; configure a persistent PostgreSQL or Neon URL before production deployment
- GitHub: pushed commit `f957f10` to `main`
- Repository: `Lakshmikant992/SmartRecruit_LLM`

Do not commit production passwords, database DSNs, API keys, SMTP credentials, or secret keys.

## Demo login accounts

Demo accounts are seeded automatically only when `DEMO_ACCOUNTS_ENABLED=true`.

| Role | Login ID | Demo password |
|---|---|---|
| Admin | `admin@smartrecruit.com` | `Admin@SmartRecruit2026!` |
| Recruiter | `recruiter@smartrecruit.com` | `Recruiter@SmartRecruit2026!` |
| Hiring Manager | `manager@smartrecruit.com` | `Manager@SmartRecruit2026!` |
| Candidate 1 | `student1@smartrecruit.com` | `Student1@SmartRecruit2026!` |
| Candidate 2 | `student2@smartrecruit.com` | `Student2@SmartRecruit2026!` |
| Candidate 3 | `student3@smartrecruit.com` | `Student3@SmartRecruit2026!` |

These are public demo credentials for local/development use. Replace them with private environment values before exposing a public production demo.

## Production administrator

Set these variables in the hosting platform. Do not add them to Git.

- `ADMIN_EMAIL`: production administrator email
- `ADMIN_PASSWORD`: a unique strong password generated outside the repository
- `SECRET_KEY`: random long signing secret
- `DEMO_ACCOUNTS_ENABLED=false` unless public demo accounts are intentionally required
- `DATABASE_URL`: persistent PostgreSQL/Neon URL
- `MONGO_URI`: production MongoDB URI
- `STORAGE_BACKEND=s3`
- `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`

Optional account environment variables:

- `DEMO_ADMIN_PASSWORD`
- `DEMO_RECRUITER_PASSWORD`
- `DEMO_MANAGER_PASSWORD`
- `DEMO_CANDIDATE_1_PASSWORD`
- `DEMO_CANDIDATE_2_PASSWORD`
- `DEMO_CANDIDATE_3_PASSWORD`
- `LOGIN_MAX_ATTEMPTS=5`
- `LOGIN_LOCKOUT_SECONDS=900`

## Login and redirect behavior

1. Open the deployed `/sign` URL.
2. Enter the account email and password.
3. The server redirects by role:
   - Admin: `/admin`
   - Recruiter: `/dashboard`
   - Hiring Manager: `/hiring-manager/dashboard`
   - Candidate: `/student`
4. Cross-role URLs are rejected or redirected by server-side role guards.

## Password reset

- Use **Forgot password** on `/sign`.
- SMTP must be configured for reset email delivery.
- Reset links expire after one hour.
- Administrators can also reset a user's password from the admin user-management screen.

## Verified locally

- 36 Flask unit tests passed.
- Admin login redirected to `/admin`.
- Recruiter login redirected to `/dashboard`.
- Hiring Manager login redirected to `/hiring-manager/dashboard`.
- Candidate 1, 2, and 3 logins redirected to `/student`.
- Incorrect passwords were rejected.
- Existing demo passwords were preserved across reseeding in the regression test.
- Login throttling was verified in the authentication test suite.

## Remaining deployment blockers

A live deployment cannot be verified because this workspace has no Render API key or service ID and no production PostgreSQL/Neon, MongoDB, or S3 credentials configured. Configure the environment variables above, deploy with `render.yaml`, then update this file with the verified public URL and private production administrator credential through a secure owner-only channel. A GitHub push does not prove that an external host is live or that production credentials work.

## Safe reseeding

The account seeder creates missing accounts only. It does not overwrite an existing email or an existing password. Demo data seeding is prohibited in production for the full sample-data script.
