import json
import os
import threading
import time
from datetime import datetime, timedelta

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_session import Session
from flask_migrate import Migrate  # type: ignore
from flask_cors import CORS
from pymongo import MongoClient
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix
from .config import Config
from .storage import check_object_storage, object_storage_configured

db = SQLAlchemy()
migrate = Migrate()
sess = Session()
_reminder_thread_started = False


def _start_interview_reminder_worker(app):
    global _reminder_thread_started
    if (
        _reminder_thread_started
        or not app.config.get('ENABLE_INTERVIEW_REMINDERS')
        or not app.config.get('MAIL_SERVER')
    ):
        return
    _reminder_thread_started = True

    def send_reminders():
        from .models import Application, Interview, Job
        from .routes import _notify_interview

        while True:
            try:
                with app.app_context():
                    now = datetime.utcnow()
                    due_interviews = (Interview.query.join(Application).join(Job)
                                      .filter(
                                          Interview.status.in_({'Scheduled', 'Rescheduled'}),
                                          Interview.reminder_sent_at.is_(None),
                                          Interview.scheduled_at > now,
                                          Interview.scheduled_at <= now + timedelta(hours=24),
                                      )
                                      .order_by(Interview.scheduled_at.asc()).limit(50).all())
                    for interview in due_interviews:
                        sent = _notify_interview(
                            interview, f'Interview reminder: {interview.application.job.title}',
                            f'Reminder: your interview for {interview.application.job.title} is scheduled for '
                            f'{interview.scheduled_at:%B %d, %Y at %H:%M} UTC.'
                        )
                        if sent:
                            interview.reminder_sent_at = now
                    try:
                        db.session.commit()
                    except Exception:
                        db.session.rollback()
                        app.logger.exception('Could not persist interview reminder delivery state.')
                    finally:
                        db.session.remove()
            except Exception:
                app.logger.exception('Interview reminder worker failed during its scheduled scan.')
            time.sleep(900)

    threading.Thread(target=send_reminders, name='interview-reminders', daemon=True).start()


def _get_mongo_collection(mongo_uri, database_name):
    if not mongo_uri:
        return None
    try:
        mongo_client = MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)
        mongo_client.admin.command('ping')
        mongodb = mongo_client[database_name]
        return mongodb['applications']
    except Exception:
        import logging

        logging.getLogger(__name__).exception('MongoDB connection check failed.')
        return None


applications_collection = None


def _enable_sqlite_foreign_keys(engine):
    if engine.dialect.name != 'sqlite':
        return

    def enable_foreign_keys(connection, _connection_record):
        cursor = connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.close()

    event.listen(engine, 'connect', enable_foreign_keys)


def _add_missing_column(table_name, column_name, column_sql):
    inspector = db.inspect(db.engine)
    if table_name not in set(inspector.get_table_names()):
        return
    existing_columns = {col['name'] for col in inspector.get_columns(table_name)}
    if column_name in existing_columns:
        return
    try:
        db.session.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_sql}"))
    except OperationalError as exc:
        db.session.rollback()
        if 'duplicate column name' not in str(exc).lower():
            raise


def ensure_db_schema():
    inspector = db.inspect(db.engine)
    tables = set(inspector.get_table_names())

    if 'user' in tables:
        user_columns = {col['name'] for col in inspector.get_columns('user')}
        if 'is_demo' not in user_columns:
            _add_missing_column('user', 'is_demo', 'is_demo BOOLEAN NOT NULL DEFAULT 0')
        if 'role' not in user_columns:
            _add_missing_column('user', 'role', "role VARCHAR(20)")
            db.session.execute(text("UPDATE user SET role = 'recruiter' WHERE role IS NULL"))
        if 'bio' not in user_columns:
            _add_missing_column('user', 'bio', 'bio TEXT')
        if 'location' not in user_columns:
            _add_missing_column('user', 'location', 'location VARCHAR(100)')
        if 'skills' not in user_columns:
            _add_missing_column('user', 'skills', 'skills TEXT')
        if 'education' not in user_columns:
            _add_missing_column('user', 'education', 'education TEXT')
        if 'experience_years' not in user_columns:
            _add_missing_column('user', 'experience_years', 'experience_years FLOAT')
        if 'created_at' not in user_columns:
            _add_missing_column('user', 'created_at', 'created_at DATETIME')
            db.session.execute(text("UPDATE user SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"))
        if 'is_active' not in user_columns:
            _add_missing_column('user', 'is_active', 'is_active BOOLEAN')
            db.session.execute(text("UPDATE user SET is_active = 1 WHERE is_active IS NULL"))

    if 'job' in tables:
        job_columns = {col['name'] for col in inspector.get_columns('job')}
        for column_name, column_sql in {
            'minimum_qualification': 'minimum_qualification VARCHAR(160)',
            'required_skills': 'required_skills TEXT',
            'number_of_openings': 'number_of_openings INTEGER NOT NULL DEFAULT 1',
            'application_deadline': 'application_deadline DATETIME',
            'is_demo': 'is_demo BOOLEAN NOT NULL DEFAULT 0',
        }.items():
            if column_name not in job_columns:
                _add_missing_column('job', column_name, column_sql)
        if 'job_type' not in job_columns:
            _add_missing_column('job', 'job_type', "job_type VARCHAR(50)")
            db.session.execute(text("UPDATE job SET job_type = 'Full-time' WHERE job_type IS NULL"))
        if 'job_role' not in job_columns:
            _add_missing_column('job', 'job_role', "job_role VARCHAR(50)")
            db.session.execute(text("UPDATE job SET job_role = 'General' WHERE job_role IS NULL"))
        if 'is_open' not in job_columns:
            _add_missing_column('job', 'is_open', 'is_open BOOLEAN')
            db.session.execute(text("UPDATE job SET is_open = 1 WHERE is_open IS NULL"))
        if 'hiring_manager_id' not in job_columns:
            _add_missing_column('job', 'hiring_manager_id', 'hiring_manager_id INTEGER')

    if 'application' in tables:
        app_columns = {col['name'] for col in inspector.get_columns('application')}
        for column_name, column_sql in {
            'is_demo': 'is_demo BOOLEAN NOT NULL DEFAULT 0',
            'screening_status': 'screening_status VARCHAR(30)',
            'screening_date': 'screening_date DATETIME',
            'matching_skills': 'matching_skills TEXT',
            'missing_skills': 'missing_skills TEXT',
            'resume_summary': 'resume_summary TEXT',
        }.items():
            if column_name not in app_columns:
                _add_missing_column('application', column_name, column_sql)
        if 'resume_id' not in app_columns:
            _add_missing_column('application', 'resume_id', 'resume_id INTEGER')
        if 'message' not in app_columns:
            _add_missing_column('application', 'message', "message TEXT")
            db.session.execute(text("UPDATE application SET message = '' WHERE message IS NULL"))
        if 'cover_note' not in app_columns:
            _add_missing_column('application', 'cover_note', 'cover_note TEXT')
        if 'ai_score' not in app_columns:
            _add_missing_column('application', 'ai_score', 'ai_score FLOAT')
            db.session.execute(text("UPDATE application SET ai_score = 0.0 WHERE ai_score IS NULL"))
        if 'submitted_resume' not in app_columns:
            _add_missing_column('application', 'submitted_resume', 'submitted_resume VARCHAR(255)')
        if 'status_history' not in app_columns:
            _add_missing_column('application', 'status_history', 'status_history TEXT')
        if 'recruiter_notes' not in app_columns:
            _add_missing_column('application', 'recruiter_notes', 'recruiter_notes TEXT')
        if 'recruiter_notes_visible' not in app_columns:
            _add_missing_column('application', 'recruiter_notes_visible', 'recruiter_notes_visible BOOLEAN')
            db.session.execute(text("UPDATE application SET recruiter_notes_visible = 0 WHERE recruiter_notes_visible IS NULL"))
        if 'interview_access' not in app_columns:
            _add_missing_column('application', 'interview_access', 'interview_access VARCHAR(20)')
            db.session.execute(text("UPDATE application SET interview_access = 'pending' WHERE interview_access IS NULL"))

    if 'interview' in tables:
        interview_columns = {col['name'] for col in inspector.get_columns('interview')}
        if 'notes_visible' not in interview_columns:
            _add_missing_column('interview', 'notes_visible', 'notes_visible BOOLEAN')
            db.session.execute(text("UPDATE interview SET notes_visible = 0 WHERE notes_visible IS NULL"))
        for column_name, column_sql in {
            'question_set_id': 'question_set_id INTEGER',
            'interviewer_names': 'interviewer_names VARCHAR(500)',
            'scheduled_timezone': 'scheduled_timezone VARCHAR(80)',
            'access_granted_at': 'access_granted_at DATETIME',
            'started_at': 'started_at DATETIME',
            'completed_at': 'completed_at DATETIME',
            'responses': 'responses TEXT',
            'ai_scores': 'ai_scores TEXT',
            'overall_score': 'overall_score FLOAT',
            'questions': 'questions TEXT',
            'config': 'config TEXT',
            'evaluation_report': 'evaluation_report TEXT',
            'recommendation': 'recommendation VARCHAR(30)',
            'recruiter_recommendation': 'recruiter_recommendation VARCHAR(30)',
            'recruiter_feedback': 'recruiter_feedback TEXT',
            'follow_up_count': 'follow_up_count INTEGER DEFAULT 0',
            'reminder_sent_at': 'reminder_sent_at DATETIME',
            'is_demo': 'is_demo BOOLEAN NOT NULL DEFAULT 0',
        }.items():
            if column_name not in interview_columns:
                _add_missing_column('interview', column_name, column_sql)

    if 'interview_feedback' in tables:
        interview_feedback_columns = {
            col['name'] for col in inspector.get_columns('interview_feedback')
        }
        if 'is_demo' not in interview_feedback_columns:
            _add_missing_column(
                'interview_feedback',
                'is_demo',
                'is_demo BOOLEAN NOT NULL DEFAULT 0',
            )

    if 'interview_question_sets' in tables:
        question_set_columns = {col['name'] for col in inspector.get_columns('interview_question_sets')}
        if 'config' not in question_set_columns:
            _add_missing_column('interview_question_sets', 'config', "config TEXT DEFAULT '{}'")
        if 'is_demo' not in question_set_columns:
            _add_missing_column(
                'interview_question_sets',
                'is_demo',
                'is_demo BOOLEAN NOT NULL DEFAULT 0',
            )

    if 'feedback_tickets' in tables:
        feedback_columns = {col['name'] for col in inspector.get_columns('feedback_tickets')}
        for column_name, column_sql in {
            'sentiment_opt_in': 'sentiment_opt_in BOOLEAN NOT NULL DEFAULT 0',
            'sentiment_label': 'sentiment_label VARCHAR(12)',
            'is_demo': 'is_demo BOOLEAN NOT NULL DEFAULT 0',
        }.items():
            if column_name not in feedback_columns:
                _add_missing_column('feedback_tickets', column_name, column_sql)

    for index_sql in (
        'CREATE INDEX IF NOT EXISTS ix_user_role ON user (role)',
        'CREATE INDEX IF NOT EXISTS ix_user_created_at ON user (created_at)',
        'CREATE INDEX IF NOT EXISTS ix_user_is_active ON user (is_active)',
        'CREATE INDEX IF NOT EXISTS ix_user_experience_years ON user (experience_years)',
        'CREATE INDEX IF NOT EXISTS ix_job_date_posted ON job (date_posted)',
        'CREATE INDEX IF NOT EXISTS ix_job_user_id ON job (user_id)',
        'CREATE INDEX IF NOT EXISTS ix_job_hiring_manager_id ON job (hiring_manager_id)',
        'CREATE INDEX IF NOT EXISTS ix_job_is_open ON job (is_open)',
        'CREATE INDEX IF NOT EXISTS ix_application_user_id ON application (user_id)',
        'CREATE INDEX IF NOT EXISTS ix_application_job_id ON application (job_id)',
        'CREATE INDEX IF NOT EXISTS ix_application_ai_score ON application (ai_score)',
        'CREATE INDEX IF NOT EXISTS ix_application_timestamp ON application (timestamp)',
        'CREATE INDEX IF NOT EXISTS ix_application_status ON application (status)',
        'CREATE INDEX IF NOT EXISTS ix_application_job_status_timestamp ON application (job_id, status, timestamp)',
        'CREATE INDEX IF NOT EXISTS ix_interview_application_id ON interview (application_id)',
        'CREATE INDEX IF NOT EXISTS ix_interview_interviewer_id ON interview (interviewer_id)',
        'CREATE INDEX IF NOT EXISTS ix_interview_scheduled_at ON interview (scheduled_at)',
        'CREATE INDEX IF NOT EXISTS ix_interview_status ON interview (status)',
    ):
        table_name = index_sql.split(' ON ', 1)[1].split(' ', 1)[0]
        if table_name in tables:
            db.session.execute(text(index_sql))

    db.session.commit()


def create_app():
    global applications_collection

    app = Flask(__name__)
    app.config.from_object(Config)
    app.secret_key = app.config['SECRET_KEY']
    if app.config['APP_ENV'] == 'production':
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config['FEEDBACK_UPLOAD_FOLDER'] = os.path.abspath(
        os.path.join(app.instance_path, app.config['FEEDBACK_UPLOAD_FOLDER'])
    )
    app.jinja_env.filters['from_json'] = json.loads
    if app.config['MAIL_SERVER']:
        if app.config['MAIL_USE_TLS'] and app.config['MAIL_USE_SSL']:
            raise RuntimeError('Configure only one SMTP transport mode: MAIL_USE_TLS or MAIL_USE_SSL.')
        if bool(app.config['MAIL_USERNAME']) != bool(app.config['MAIL_PASSWORD']):
            raise RuntimeError('Configure both MAIL_USERNAME and MAIL_PASSWORD, or neither.')

    if os.environ.get('APP_ENV', 'development').lower() == 'production' and not os.environ.get('SECRET_KEY'):
        raise RuntimeError('SECRET_KEY must be configured when APP_ENV=production')
    if os.environ.get('APP_ENV', 'development').lower() == 'production':
        missing = []
        if not os.environ.get('DATABASE_URL') or app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:'):
            missing.append('DATABASE_URL must point to a persistent PostgreSQL database')
        else:
            database_url = make_url(app.config['SQLALCHEMY_DATABASE_URI'])
            if (database_url.host or '').lower().endswith('.neon.tech'):
                ssl_mode = database_url.query.get('sslmode')
                if ssl_mode not in {'require', 'verify-ca', 'verify-full'}:
                    missing.append('Neon DATABASE_URL must require TLS with sslmode=require')
        if not app.config['MONGO_URI']:
            missing.append('MONGO_URI must be configured')
        if app.config['STORAGE_BACKEND'] != 's3' or not object_storage_configured():
            missing.append('STORAGE_BACKEND=s3 and S3 object storage credentials must be configured')
        if missing:
            raise RuntimeError('Production configuration is incomplete: ' + '; '.join(missing))

    if app.config['CORS_ORIGINS']:
        CORS(app, origins=app.config['CORS_ORIGINS'], supports_credentials=True)

    applications_collection = _get_mongo_collection(
        app.config['MONGO_URI'],
        app.config['MONGO_DB_NAME'],
    )

    db.init_app(app)
    with app.app_context():
        _enable_sqlite_foreign_keys(db.engine)
    migrate.init_app(app, db)
    if app.config['SESSION_TYPE'] not in {'secure_cookie', 'null'}:
        sess.init_app(app)

    with app.app_context():
        from . import models
        db.create_all()
        ensure_db_schema()
        from .account_seeding import seed_configured_accounts
        seed_configured_accounts(app)
        if app.config['STORAGE_BACKEND'] == 'local':
            from .utils import create_upload_folders

            create_upload_folders(app)
            os.makedirs(app.config['FEEDBACK_UPLOAD_FOLDER'], exist_ok=True)
        from .routes import main as main_blueprint
        app.register_blueprint(main_blueprint)

        _start_interview_reminder_worker(app)
        return app


class _LazyWSGIApplication:
    def __init__(self):
        self._application = None
        self._lock = threading.Lock()

    def __call__(self, environ, start_response):
        if self._application is None:
            with self._lock:
                if self._application is None:
                    self._application = create_app()
        return self._application(environ, start_response)


app = _LazyWSGIApplication()
