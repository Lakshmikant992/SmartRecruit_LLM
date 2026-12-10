# **RucRut - Intelligent Recruitment Optimization System**

## **Overview**
RucRut is an advanced AI-powered recruitment system designed to enhance and streamline the hiring process for both **job providers** and **candidates**. The platform leverages cutting-edge **Natural Language Processing (NLP)** and **AI models** to generate tailored interview questions based on the candidate’s CV and job requirements, automatically evaluate their responses, and provide comprehensive feedback.

This system is built using **Flask**, **SQLAlchemy**, **MongoDB**, and **Hugging Face's NLP models**, with a focus on offering efficient, bias-reducing, and personalized recruitment experiences.

---

## **Features**

### **For Job Providers**
- **Dashboard**: Manage job postings and track candidate applications in real-time.
- **Job Posting Creation**: Create and modify job postings with detailed specifications.
- **AI-Generated Interview Questions**: Automatically generate interview questions based on candidate CV and job description.
- **Automatic Feedback and Scoring**: Receive AI-driven feedback and score candidates based on their interview responses.
- **AI Interview Screening**: Create role-specific interview question sets, invite candidates in bulk, schedule sessions, and review transcripts, six-dimension evaluations, and recruiter overrides.
- **Hiring Manager Workspace**: Assign jobs to hiring managers, who can review interviews and candidate reports only for jobs assigned to their account.
- **Analytics and Reports**: View candidate performance metrics through various graphs, such as age distribution, score comparisons, and top performers.

### **For Candidates**
- **Job Search and Application**: Browse and apply for job postings in just a few clicks.
- **AI-Powered Interviews**: Experience tailored interview questions based on your CV and the specific job requirements.
- **Immediate Feedback**: Get real-time feedback on interview responses to improve performance.

---

## **Setup and Installation**

To set up the RucRut application locally, follow these steps:

### **Requirements**
- **Python 3.11+**
- **Flask 3.1.1** (see `requirements.txt`)
- **PostgreSQL or SQLite** through SQLAlchemy
- **MongoDB Atlas** for document-store features

### **Steps**
1. **Obtain the repository**:
   ```bash
   git clone https://github.com/Lakshmikant992/SmartRecruit_LLM.git
   cd SmartRecruit_LLM
   ```

2. **Create an isolated Python environment and install dependencies**:
   ```bash
   python -m venv .venv
   ```
   On Windows PowerShell, activate it with:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```
   On macOS or Linux:
   ```bash
   source .venv/bin/activate
   ```
   Then install the pinned project dependencies:
   ```bash
   pip install -r requirements.txt
   ```

3. **Set up environment variables**:
   - Copy `.env.example` to `.env` (`Copy-Item .env.example .env` in Windows PowerShell).
   - SQLite is the local relational database default. `DATABASE_URL` is read by
     SQLAlchemy; the app creates `site.db` on startup.
   - `MONGO_URI` is optional locally. To connect MongoDB, set it to your actual
     MongoDB connection URI and set `MONGO_DB_NAME` to the database name. Do not
     use the sample/example URI as credentials.
   - To use Neon, set `DATABASE_URL` in the ignored `.env` file to the DSN
     supplied by Neon, using the `postgresql+psycopg` driver and TLS:
     `postgresql+psycopg://USER:PASSWORD@HOST/DATABASE?sslmode=require`.
     SQLAlchemy uses a 10-second connection timeout, pre-ping, and a bounded
     connection pool for PostgreSQL. Do not copy the placeholder values into
     `.env`; keep the real DSN out of Git and logs.
   - Configure secrets and optional services (SMTP, S3, Hugging Face) only with
     real credentials in your ignored `.env`; do not commit that file.

4. **Run the Flask application**:
   ```bash
   python run.py
   ```
   The application will be available on `http://localhost:5000`.
   Check component status at `http://localhost:5000/health` and the SQL
   database at `http://localhost:5000/health/db`. `/healthz` remains available
   as the readiness check.

The app preserves the existing additive schema checks on startup. Flask-Migrate
now records a non-destructive baseline; the first upgrade creates only missing
tables and validates required columns without dropping existing tables or rows.
Run migrations explicitly before deploying:

```powershell
python -m flask --app app:create_app db upgrade
```

Render runs this upgrade before starting Gunicorn. The baseline intentionally
cannot be downgraded because removing legacy tables could destroy application
data. Create reviewed migration revisions for future schema changes.

Run a safe database check from the project directory with
`python scripts\database_healthcheck.py`. It checks SQL connectivity, required
model tables, pooled reconnection, and a temporary-table read/write probe. If
MongoDB is configured, it also pings the server and uses a uniquely named
temporary collection that is removed afterward. Connection strings and
credentials are never included in the report. MongoDB is optional in local
development but required when `APP_ENV=production`.

Run `python scripts\integration_healthcheck.py` to check configured SQL,
PostgreSQL/Neon, MongoDB, AI, and SMTP integrations separately. The AI check
makes a minimal inference request only when `API_TOKEN` is configured. The
SMTP check validates connection/TLS/authentication but never sends an email.
Unconfigured optional integrations are reported as `NOT_CONFIGURED`.

For local development, sessions use Flask's signed secure-cookie backend by
default. Set `SESSION_TYPE=redis` only if you configure a shared Redis service.
Production deployments should always set a strong `SECRET_KEY`.

### Optional external integrations

- **MongoDB:** `MONGO_URI` and `MONGO_DB_NAME` configure the document store.
  MongoDB is optional in local development and required by the current
  production configuration. The health endpoint reports its status separately
  from SQL.
- **Hugging Face AI:** `API_TOKEN` and `API_URL` configure AI interview
  question generation and evaluation. Without a real token, external AI
  evaluation is reported as unavailable; no AI score is fabricated. The local
  resume/job similarity feature remains a separate lexical matcher.
- **SMTP:** Set `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`,
  and `MAIL_DEFAULT_SENDER` (or the legacy `MAIL_FROM`). Choose exactly one
  secure transport: `MAIL_USE_TLS=true` for STARTTLS or `MAIL_USE_SSL=true`
  for implicit TLS (port 465 by default; STARTTLS uses port 587 by default).
  Email-dependent actions remain in-app when SMTP is not configured; the app
  does not claim delivery when sending fails.
- **Neon connectivity:** A local SQLite health result is not evidence that
  Neon is reachable. Run `python scripts\database_healthcheck.py` only after
  setting the actual Neon DSN in `.env`; it probes SQL with `SELECT 1` and
  temporary read/write operations without printing the DSN.

### Account and candidate features

- Deployment account and demo login details: `DEPLOYMENT_CREDENTIALS.md`

- Public registration supports Student, Recruiter, and Hiring Manager roles.
- Administrator accounts must be provisioned by an existing administrator.
- Password reset requests send one-hour secure links when SMTP is configured.
- Candidates can save jobs, complete profiles, upload resumes, apply, track applications,
  submit feedback tickets, and open scheduled AI interviews.

### Tests

Run the focused Flask test suite with:

```bash
python -m unittest discover -s tests -v
```

Check dependency consistency in the activated project virtual environment:

```bash
python -m pip check
```

Run the browser end-to-end suite with:

```bash
npm install
npx playwright install chromium
npm run test:e2e
```

The Playwright suite starts an isolated Flask server with a disposable SQLite
database, seeded test accounts, and temporary upload folders. It does not use
the configured `.env` database or the local application database.

### Security and performance behavior

- Session-authenticated state-changing requests require a CSRF token. Browser
  pages include the token in forms and same-origin JavaScript requests.
- Responses include common security headers, including CSP,
  `X-Content-Type-Options`, `X-Frame-Options`, referrer policy, and production
  HSTS.
- Candidate jobs and application lists use bounded pagination. Frequently used
  role, status, ownership, timestamp, and interview columns have database indexes.
- Hiring managers can view resumes and completed reports only for jobs assigned
  to their account. Their recommendations are recorded separately; final hiring
  decisions remain authorized recruiter actions.

6. **Access MongoDB**:
   - Ensure MongoDB is running, and it's properly configured in the `.env` file.

### AI interview screening configuration

The recruiter screening workspace uses the existing Hugging Face `API_URL` and
`API_TOKEN` settings to generate questions, adaptive follow-ups, and structured
evaluations. If the AI evaluation endpoint is unavailable, the report marks its
score as provisional so recruiters know to review the transcript before deciding.
Candidates can type answers or use browser speech-to-text and speech playback where
supported; this feature does not record or retain audio.

Configure `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USE_TLS`, `MAIL_USERNAME`,
`MAIL_PASSWORD`, and `MAIL_FROM` to deliver interview invitations and schedule
changes. With SMTP configured and `ENABLE_INTERVIEW_REMINDERS=true`, the single
web worker checks every 15 minutes for scheduled interviews beginning within 24
hours and sends one reminder. The included Render command runs one worker; keep it
at one worker while using the in-process reminder service. Without SMTP, interview
access still works in-app and the recruiter receives a notice that email delivery
is unavailable.

Hiring Manager accounts can be created from sign-up or by an administrator. A
recruiter assigns a manager to a job from its create/edit form. The manager
workspace at `/hiring-manager/dashboard` provides assigned-job pipelines,
searchable and paginated candidate reviews, screening context, same-job
comparisons, interview scheduling and evaluations, decision history, recruiter
messages, tasks, notifications, analytics, and CSV export. Manager routes enforce
job assignment on the server; match scores are advisory and manager actions do
not grant final-offer authority. Candidate profiles store location, skills,
education, and experience for role-related review.

### Student feedback and support

Students can submit and track feedback from **Feedback & Support**. Tickets,
responses, resolution dates, and optional attachments are stored in the application
database. Attachments are kept outside the public static directory and can only be
downloaded by the ticket owner or staff authorized for that ticket. Supported
attachments are PDF, PNG, JPG, WEBP, and TXT files up to 5 MB.

Administrators and recruiters can open **Student Feedback** from their sidebar.
Administrators can review all tickets, assign staff, manage ticket status, add
public replies or staff-only notes, and export filtered results to CSV. Recruiters
can review tickets related to their own jobs or tickets assigned to them. Configure
the existing `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USE_TLS`, `MAIL_USERNAME`,
`MAIL_PASSWORD`, and `MAIL_FROM` settings to deliver submission, response,
resolution, and staff notifications by email; tickets remain available in-app if
SMTP is not configured. Administrators control whether new student submissions
may be anonymous from the feedback management page; anonymous tickets remain
associated with the student's account for private ticket tracking, while the
student's name and email are hidden from staff views and exports.
Optional AI sentiment is disabled by default. To offer it, configure the existing
`API_TOKEN` and `API_URL`, set `FEEDBACK_AI_SENTIMENT_ENABLED=true`, and students
must separately opt in on each submission. Only the feedback category, subject,
and text are sent to the configured Hugging Face endpoint; sentiment labels are
stored as assistive metadata and staff should review the original feedback.

---

## Development demo data

Set `DEMO_MODE=true` and `APP_ENV=development`, then seed the development database:

```powershell
$env:DEMO_MODE="true"
$env:APP_ENV="development"
python scripts\seed_demo_data.py
```

The seeder is idempotent and creates 42 explicitly marked demo accounts
(3 accounts per role plus 30 additional candidate accounts), 10 jobs,
55 applications, 15 interviews, 15 feedback tickets, notifications, and
activity records. It refuses to run when `APP_ENV=production`.

Common demo password: `Demo@12345`

Reset only explicitly marked demo records after confirmation:

```powershell
$env:DEMO_MODE="true"
python scripts\seed_demo_data.py --reset
```

The reset command does not delete real users or other records that are not
marked as demo data.

---

## **How to Use the Application**

### **Job Providers**
1. **Sign up and Log in**.
2. **Create Job Postings**: Add jobs with specific titles, locations, descriptions, and other necessary information.
3. **Manage Applications**: Review candidates’ CVs, interview responses, and scores.
4. **Track Data**: Use the dashboard to view visual insights such as the top 3 candidates, score comparisons, and other analytics.

### **Candidates**
1. **Browse Jobs**: Search and apply for jobs that match your skills.
2. **AI Interview**: Participate in personalized interviews generated based on your CV.
3. **Get Feedback**: Receive instant feedback and improve based on AI evaluations.

---

## **Technologies Used**

- **Backend**: Flask, SQLAlchemy, MongoDB
- **Frontend**: HTML5, CSS3, JavaScript
- **AI Models**: Hugging Face Transformers, Sentence Transformers
- **PDF Parsing**: PDFPlumber

---

## **Contributing**

We welcome contributions to improve the functionality of RucRut. If you'd like to contribute, please:

1. Fork the repository.
2. Create a new branch for your feature/bug fix.
3. Submit a pull request.

---

## **License**

This project is licensed under the **3DSF License**.

---

## **SmartRecruit_LLM**

This project is also available on GitHub: [SmartRecruit_LLM](https://github.com/Lakshmikant992/SmartRecruit_LLM)

## Free-tier deployment

The checked-in [Render Blueprint](./render.yaml) deploys the existing Flask/Jinja
application as one web service. GitHub Actions runs tests on pushes to `main` and
pull requests; Render is configured to deploy a push to `main` only after all
repository checks pass. No separate frontend, Docker service, or paid compute is
required.

Recommended free-tier services:

- **Application:** Render Free Web Service
- **Relational database:** Neon Free PostgreSQL
- **Document database:** MongoDB Atlas M0 Free cluster
- **Uploads:** Cloudflare R2 Standard storage, using the monthly free allowance

### One-time setup

1. **Create the databases.** Create a Neon Free project and copy its PostgreSQL
   connection string with TLS enabled. Create a MongoDB Atlas M0 cluster, database
   user, and network access rule for Render; copy its `mongodb+srv://` URI. Keep
   both database credentials private.
2. **Create persistent upload storage.** Create an R2 Standard bucket and an S3
   API token restricted to that bucket with object read/write access. Copy the
   account-specific R2 endpoint, bucket name, access key, and secret key. Use the
   Standard class so the documented free allowance applies. Existing files in a
   local `app/static/uploads` directory are not copied automatically; migrate any
   files that must be retained to the matching `cv/`, `photos/`, or `feedback/`
   bucket prefix before switching production traffic.
3. **Connect GitHub to Render.** In Render, choose **New → Blueprint**, authorize
   GitHub if prompted, select `Lakshmikant992/SmartRecruit_LLM` and branch `main`,
   then review `render.yaml`. Keep the Web Service plan set to **Free**. Configure
   the prompted database and R2 values before the first deployment; production
   startup intentionally refuses SQLite, missing MongoDB, or local-only uploads.
   Do not add a Render Postgres database or paid resource.
4. **Wait for the first successful deployment.** The Blueprint has
   `autoDeployTrigger: checksPass`: the GitHub Actions `deployment-check` workflow
   must pass before Render automatically deploys each later commit pushed to
   `main`. The same Flask service serves both HTML pages and backend routes.
5. **Verify the live service.** Open the Render `onrender.com` URL and its
   `/healthz` endpoint. Health returns `200` only when PostgreSQL, configured
   MongoDB, and object storage respond. The admin sidebar's **Deployment Status**
   page shows application/backend state, configuration checks, GitHub build runs,
   and Render deploy history. To enable Render deploy history, create a
   **read-only** Render API key with service/deploy read access and configure
   `RENDER_API_KEY` and the service ID (`RENDER_SERVICE_ID`) in the service's
   environment. Render supplies `RENDER_SERVICE_ID` automatically. The page links
   to Render for the actual deploy/build logs; the key is never sent to the browser.
   GitHub Actions status for this public repo is read through GitHub's public API.

The Blueprint generates `SECRET_KEY`; do not commit real credentials. See
`.env.example` for the full variable list. Hugging Face (`API_TOKEN`), SMTP, and
Render monitoring are optional; without them, AI calls, email, and live Render
history are unavailable and the status page says so. There is deliberately no
**Deploy Now** button because this application does not implement a separate
authenticated deploy trigger.

### Production behavior and free-tier limits

Render installs `requirements.txt` and starts
`gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 2 --timeout 120 app:app`.
The package WSGI entry point also supports the `gunicorn app:app` command currently
used by existing Render service settings; `run:app` remains available for local
development and is checked in CI.
The single worker preserves the existing in-process interview reminder behavior.
Secure-cookie sessions work without a local session directory. All CVs, photos,
and feedback attachments go through the storage adapter; production requires the
configured S3-compatible bucket and does not fall back to Render's ephemeral disk.

Render Free services sleep after 15 minutes without traffic and can take about a
minute to wake; their local filesystem is discarded on restarts, deploys, and
sleep. Render's included free web-service hours, build minutes, and bandwidth are
limited; check its current usage dashboard and do not upgrade automatically.
Neon Free scales to zero when idle and has compute/storage quotas. MongoDB Atlas
M0 currently includes 512 MB storage and shared resources. Cloudflare R2 Standard
currently includes 10 GB-month storage, 1 million Class A requests, and 10 million
Class B requests monthly; usage above included limits can be billed if billing is
enabled. These free tiers have provider-specific limits and are suitable for demos
and evaluation, not guaranteed production availability. Keep backups of important
database records and monitor quotas.

The application still creates missing SQLAlchemy tables and applies the existing
additive schema checks on startup. These checks do not drop tables or columns, but
there is no committed Flask-Migrate revision history; review and back up a
production database before schema changes. The deployment does not seed or delete
database records.

Hugging Face model inference is a separate external service: API availability,
rate limits, and possible usage charges depend on the selected model/account.
`API_TOKEN` is optional and should be configured only after reviewing the provider's
current pricing and data-handling terms. Interview reminders and password-reset
emails also require an SMTP provider, which may have its own costs/limits. Local
Sentence Transformer embeddings are excluded from the free web build to avoid its
large model/runtime footprint; install `requirements-local-ai.txt` only for local
development where that optional feature is explicitly enabled.

---