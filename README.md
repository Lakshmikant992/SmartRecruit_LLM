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
- **Flask 2.2.3**
- **MongoDB 4.7.0**
- **SQLAlchemy 2.0.8**

### **Steps**
1. **Obtain the repository**:
   ```bash
   git clone git@github.com:Lakshmikant992/RucRut.git
   cd RucRut
   ```

2. **Install required packages**:
   ```bash
   pip install -r requirements.txt
   ```

3. **Set up environment variables**:
   - Ensure to configure your `.env` file with the necessary environment variables for the Flask application, MongoDB connection, and Hugging Face API credentials.

4. **Initialize the database**:
   - Set up your SQLite database:
     ```bash
     flask db upgrade
     ```

5. **Run the Flask application**:
   ```bash
   flask run
   ```
   The application will be available on `http://localhost:5000`.

For local development, sessions use Flask's signed secure-cookie backend by
default. Set `SESSION_TYPE=filesystem`, `SESSION_TYPE=redis`, or
`SESSION_TYPE=sqlalchemy` only when you need a server-side session backend.
Production deployments should always set a strong `SECRET_KEY`.

### Account and candidate features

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
recruiter assigns a manager to a job from its create/edit form; that manager then
sees only the assigned job's interview list and reports.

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

This project is also available on GitHub: [SmartRecruit_LLM](https://github.com/Lakshmikant992/SmartRecruit_LLM.git)

## Free-tier deployment

The repository includes `render.yaml` for a single Render Web Service. Because the
frontend is server-rendered Flask/Jinja, the same HTTPS service serves the pages and
the API; no separate JavaScript frontend build is required.

Recommended free-tier services:

- **Application:** Render Free Web Service
- **Relational database:** Neon Free PostgreSQL
- **Document database:** MongoDB Atlas Free cluster

Create the Neon and Atlas databases first, then create the Render service from this
repository. Configure the following Render environment variables without committing
their values:

`SECRET_KEY`, `DATABASE_URL`, `MONGO_URI`, `MONGO_DB_NAME`, `API_TOKEN`,
`APP_ENV=production`, `SESSION_TYPE=filesystem`, `CORS_ORIGINS`, and
`MAX_CONTENT_LENGTH=16777216`.

Render uses `pip install -r requirements.txt` to build and
`gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 2 --timeout 120 run:app` to
start. The health check is `/healthz`. The application creates missing relational
tables on startup and applies its existing additive schema checks; there is no
committed Flask-Migrate revision history yet, so review a production schema migration
before changing existing tables.

Free Render filesystems are ephemeral, so uploaded CVs, profile photos, and local
filesystem sessions are not durable across restarts. Use object storage and Redis
before treating this as a production system with persistent uploads or shared sessions.
Render Free Web Services also sleep after inactivity, and Neon Free and MongoDB Atlas
Free have storage, compute, and throughput limits. See `.env.example` for local
variable names and `render.yaml` for the deployment contract.

---