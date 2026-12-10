from flask import Blueprint, render_template, redirect, url_for, flash, request, session, g, current_app, abort, jsonify, send_file, has_app_context
from markdown import markdown
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from email.message import EmailMessage
from io import BytesIO, StringIO
import csv
import smtplib
import ssl
import os
import uuid
import re
import pdfplumber  # type: ignore
import logging
import time
import json
import mimetypes
import secrets
import hmac
from urllib.parse import urlparse
from sqlalchemy import and_, event, func, or_, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as SQLAlchemySession, joinedload, selectinload
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from . import db, applications_collection
from .models import (
    Application,
    DemoActivity,
    DemoNotification,
    FeedbackResponse,
    FeedbackSettings,
    FeedbackTicket,
    HiringManagerDecision,
    HiringManagerInterviewReview,
    HiringManagerMessage,
    HiringManagerTask,
    Interview,
    InterviewFeedback,
    InterviewQuestionSet,
    Job,
    SavedJob,
    User,
)
from .utils import allowed_file, evaluate_cv, extract_score, generate_interview_questions, generate_interview_followup, evaluate_interview_transcript, analyze_feedback_sentiment, generate_feedback, convert_keys_to_strings, extract_resume_text, rank_resume_comparison, evaluate_interview_response
from .storage import check_object_storage, delete_upload, read_upload, save_upload, uploaded_bytes_response, uploaded_media_url

main = Blueprint('main', __name__)

_LOGIN_ATTEMPTS = {}


def _password_is_strong(password):
    return (
        len(password) >= 12
        and re.search(r'[a-z]', password)
        and re.search(r'[A-Z]', password)
        and re.search(r'[0-9]', password)
        and re.search(r'[^A-Za-z0-9]', password)
    )


def _login_attempt_key(email):
    ip = request.headers.get('X-Forwarded-For', request.remote_addr or 'unknown').split(',', 1)[0].strip()
    return ip, email.strip().lower()


def _login_is_locked(email):
    key = _login_attempt_key(email)
    cutoff = time.monotonic() - current_app.config['LOGIN_LOCKOUT_SECONDS']
    attempts = [attempted_at for attempted_at in _LOGIN_ATTEMPTS.get(key, []) if attempted_at >= cutoff]
    _LOGIN_ATTEMPTS[key] = attempts
    return len(attempts) >= current_app.config['LOGIN_MAX_ATTEMPTS']


def _record_login_failure(email):
    key = _login_attempt_key(email)
    cutoff = time.monotonic() - current_app.config['LOGIN_LOCKOUT_SECONDS']
    attempts = [attempted_at for attempted_at in _LOGIN_ATTEMPTS.get(key, []) if attempted_at >= cutoff]
    attempts.append(time.monotonic())
    _LOGIN_ATTEMPTS[key] = attempts


def _clear_login_attempts(email):
    _LOGIN_ATTEMPTS.pop(_login_attempt_key(email), None)


def get_model_or_404(model, identity):
    instance = db.session.get(model, identity)
    if instance is None:
        abort(404)
    return instance


def mongo_safe_find_one(query):
    if applications_collection is None:
        return None
    return applications_collection.find_one(query)


def mongo_safe_insert(data):
    if applications_collection is None:
        return False
    applications_collection.insert_one(data)
    return True

INTERVIEW_STATUSES = {'Scheduled', 'Completed', 'Cancelled', 'Rescheduled', 'No Show'}
INTERVIEW_DECISIONS = {'Selected', 'Rejected', 'On Hold', 'Next Round'}
AI_INTERVIEW_STATUSES = {'Invited', 'In Progress', 'Completed', 'Revoked'}
APPLICATION_STATUSES = {
    'Applied', 'Under Review', 'On Hold', 'Interview', 'Interview Scheduled',
    'Interview Completed', 'Shortlisted', 'Next Round', 'Selected',
    'Offered', 'Rejected', 'Withdrawn',
}
HIRING_MANAGER_DECISION_STATUSES = {
    'recommend_shortlist': 'Shortlisted',
    'approve_next_round': 'Next Round',
    'request_interview': None,
    'request_recruiter_review': None,
    'hold': 'On Hold',
    'reject': 'Rejected',
    'recommend_final_selection': 'Selected',
}
HIRING_MANAGER_DECISION_LABELS = {
    'recommend_shortlist': 'Candidate recommended for shortlisting',
    'approve_next_round': 'Candidate approved for the next round',
    'request_interview': 'Additional interview requested',
    'request_recruiter_review': 'Recruiter review requested',
    'hold': 'Candidate placed on hold',
    'reject': 'Candidate rejected by hiring manager',
    'recommend_final_selection': 'Candidate recommended for final selection',
}
FEEDBACK_CATEGORIES = {
    'Platform Experience', 'Resume Screening', 'AI Interview Experience',
    'Recruiter Communication', 'Job Application Process', 'Technical Issues', 'Other',
}
FEEDBACK_STATUSES = {'Submitted', 'Under Review', 'In Progress', 'Resolved'}
FEEDBACK_ATTACHMENT_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg', 'webp', 'txt'}

JOB_JUNK_TERMS = {'jbfvdgj jd'}


def _clean_job_value(value, fallback='Not specified'):
    value = re.sub(r'\[seed:\s*[^\]]+\]', '', str(value or ''), flags=re.IGNORECASE).strip()
    return value if value.lower() not in JOB_JUNK_TERMS and value else fallback


def _format_salary(value):
    raw = _clean_job_value(value, '')
    if not raw:
        return 'Not specified'
    numbers = re.findall(r'\d+(?:\.\d+)?', raw.replace(',', ''))
    if not numbers:
        return 'Not specified'
    formatted = [f'₹{float(number):,.0f}' for number in numbers[:2]]
    return f'{formatted[0]} – {formatted[1]} / year' if len(formatted) > 1 else f'{formatted[0]} / year'


def _valid_job_posting(title, location, experience, description, salary, job_role):
    values = (title, location, experience, description, salary, job_role)
    if any(not value for value in values) or len(title) < 3 or len(description) < 40:
        return False
    if any(term in ' '.join(values).lower() for term in JOB_JUNK_TERMS) or re.search(r'\[seed:', ' '.join(values), re.IGNORECASE):
        return False
    return bool(re.search(r'\d', salary))


def _organization_hiring_managers(recruiter):
    organization_managers = (
        User.query.filter_by(
            role='hiring_manager',
            company_name=recruiter.company_name,
            is_active=True,
        )
        .order_by(User.first_name.asc(), User.last_name.asc())
        .all()
    )
    if organization_managers:
        return organization_managers
    return (
        User.query.filter_by(role='hiring_manager', is_active=True)
        .order_by(User.first_name.asc(), User.last_name.asc())
        .all()
    )


def _resolve_hiring_manager(recruiter, manager_id):
    if not manager_id:
        return None
    manager = db.session.get(User, manager_id)
    if (
        manager is None
        or manager.role != 'hiring_manager'
        or not manager.is_active
    ):
        return None
    available_managers = _organization_hiring_managers(recruiter)
    if manager.id not in {item.id for item in available_managers}:
        return None
    return manager


@main.app_template_filter('job_salary')
def job_salary(value):
    return _format_salary(value)


@main.app_template_filter('clean_job')
def clean_job(value):
    return _clean_job_value(value)


@main.app_template_filter('time_ago')
def time_ago(value):
    if not value:
        return 'Recently'
    days = max(0, (datetime.utcnow() - value).days)
    return 'Today' if days == 0 else f'{days} day{"s" if days != 1 else ""} ago'


@main.app_context_processor
def upload_template_helpers():
    return {'upload_url': uploaded_media_url}


def _status_history(application):
    try:
        history = json.loads(application.status_history or '[]')
    except (TypeError, ValueError):
        history = []
    if not isinstance(history, list):
        history = []
    if not history:
        history = [{'status': 'Applied', 'timestamp': (application.timestamp or datetime.utcnow()).isoformat()}]
    return history


def _interview_access_value(application):
    return (getattr(application, 'interview_access', None) or 'pending').strip().lower()


def _set_application_status(application, status):
    status = 'Offered' if status == 'Accepted' else status
    if status not in APPLICATION_STATUSES:
        return
    if application.status == status:
        return
    application.status = status
    history = _status_history(application)
    if not history or history[-1].get('status') != status:
        history.append({'status': status, 'timestamp': datetime.utcnow().isoformat()})
    application.status_history = json.dumps(history)
    if application.user and application.user.email:
        notification_key = application.id or id(application)
        db.session().info.setdefault('application_status_notifications', {})[notification_key] = (
            application.user.email,
            f'Application status updated: {application.job.title}',
            f'Your application for {application.job.title} is now {status}. '
            'Sign in to SmartRecruit to view the latest details.',
        )


def _question_list(raw_questions):
    if isinstance(raw_questions, list):
        return [str(item).strip() for item in raw_questions if str(item).strip()]
    questions = []
    for line in str(raw_questions or '').splitlines():
        cleaned = re.sub(r'^\s*(?:\d+|[-*])(?:[.)-])?\s*', '', line).strip()
        if cleaned and len(cleaned) > 12:
            questions.append(cleaned)
    return questions[:10]


def _scheduled_utc(date_value, time_value, offset_minutes):
    local = datetime.strptime(f'{date_value} {time_value}', '%Y-%m-%d %H:%M')
    offset = int(offset_minutes or 0)
    return local.replace(tzinfo=timezone(timedelta(minutes=-offset))).astimezone(timezone.utc).replace(tzinfo=None)


def _ai_interview_config(payload):
    difficulty = str(payload.get('difficulty', 'Medium')).strip()
    interview_type = str(payload.get('interview_type', 'Technical')).strip()
    try:
        question_count = int(payload.get('question_count', 8))
        duration = int(payload.get('duration_minutes', 30))
    except (TypeError, ValueError):
        raise ValueError('Choose a valid question count and interview duration.')
    if difficulty not in {'Easy', 'Medium', 'Hard'}:
        raise ValueError('Choose Easy, Medium, or Hard difficulty.')
    if interview_type not in {'Technical', 'HR', 'Behavioral', 'Coding', 'Communication'}:
        raise ValueError('Choose a supported interview type.')
    if question_count < 5 or question_count > 10:
        raise ValueError('Choose between 5 and 10 base questions.')
    if duration not in {15, 30, 45, 60}:
        raise ValueError('Duration must be 15, 30, 45, or 60 minutes.')
    return {
        'difficulty': difficulty,
        'interview_type': interview_type,
        'question_count': question_count,
        'duration_minutes': duration,
        'skills': str(payload.get('required_skills', '')).strip()[:1500],
        'qualifications': str(payload.get('qualifications', '')).strip()[:1500],
        'criteria': str(payload.get('evaluation_criteria', '')).strip()[:1500],
    }


def _ai_interview_question_set(job, config=None):
    config = config or {}
    context = '\n'.join((
        f"Role: {job.title}",
        f"Interview type: {config.get('interview_type', 'Technical')}",
        f"Difficulty: {config.get('difficulty', 'Medium')}",
        f"Required skills: {config.get('skills') or 'Use the skills in the job description.'}",
        f"Qualifications: {config.get('qualifications') or 'Use the qualifications in the job description.'}",
    ))
    question_count = int(config.get('question_count', 8))
    generated = generate_interview_questions(
        context, f"{job.description}\n\nInterview instructions:\n{context}",
        max_retries=2, question_count=question_count,
    )
    questions = _question_list(generated)
    ai_generated = len(questions) >= question_count
    if not ai_generated:
        fallback_by_type = {
            'HR': [
                'What interests you about this role and organization?',
                'Which work environment helps you do your best work?',
                'How do you prioritize when several deadlines compete?',
                'Describe how you respond to constructive feedback.',
                'What motivates you to stay engaged with challenging work?',
                'What would you like to learn in your next role?',
                'How do you build trust with a new team?',
                'Describe a workplace challenge you handled professionally.',
                'What support helps you succeed during onboarding?',
                'What questions do you have about the role?',
            ],
            'Behavioral': [
                'Tell me about a difficult goal you achieved and how you approached it.',
                'Describe a disagreement at work and how you resolved it.',
                'Tell me about a mistake you made and what you changed afterward.',
                'Describe a time you had to adapt to a significant change.',
                'How have you helped a teammate overcome a blocker?',
                'Give an example of a decision you made with incomplete information.',
                'Describe a time you received feedback that changed your approach.',
                'Tell me about a project that did not go as planned.',
                'How do you stay organized when priorities change?',
                'Describe a result you are proud of and your contribution to it.',
            ],
            'Coding': [
                'How would you break a complex problem in this role into testable steps?',
                'Describe how you choose data structures for a performance-sensitive task.',
                'How do you test edge cases in code you have not written before?',
                'Explain a trade-off between readability and optimization you have made.',
                'How do you investigate a defect that cannot be reproduced consistently?',
                'What review practices help you catch correctness issues?',
                'How would you safely refactor a heavily used component?',
                'Describe an algorithm or implementation you improved and why.',
                'How do you assess the complexity of your solution?',
                'What would you monitor after deploying a code change?',
            ],
            'Communication': [
                'How do you explain a complex topic to someone unfamiliar with it?',
                'Describe a time you changed your message for a different audience.',
                'How do you confirm that shared expectations are understood?',
                'Tell me about a difficult conversation you handled constructively.',
                'How do you communicate risks when a deadline is approaching?',
                'What makes written project updates useful to your teammates?',
                'Describe how you gather input from people with different perspectives.',
                'How do you respond when you realize your message was misunderstood?',
                'Tell me about a presentation or explanation that influenced a decision.',
                'How do you keep stakeholders informed when plans change?',
            ],
        }
        questions = fallback_by_type.get(config.get('interview_type'), [
            f'Which skills required for the {job.title} role have you applied in a real project?',
            'Walk through a challenging problem you solved and how you validated the outcome.',
            'How do you evaluate trade-offs among reliability, delivery speed, and maintainability?',
            'Describe a solution you improved after reviewing evidence or feedback.',
            'How do you test work that has important edge cases?',
            'What steps do you take when the root cause of an issue is unclear?',
            'Describe a time you collaborated across roles to deliver a result.',
            'How do you explain a role-related decision to a non-specialist?',
            'Which requirement in this job description would you like to discuss further?',
            'What would you prioritize during your first weeks in this role?',
        ])
    return questions[:question_count], ai_generated


def _interview_questions(interview):
    if interview.questions:
        try:
            questions = json.loads(interview.questions)
            if isinstance(questions, list):
                return _question_list(questions)
        except (TypeError, ValueError):
            logging.warning('Interview %s has invalid stored questions.', interview.id)
    if interview.question_set:
        try:
            return _question_list(json.loads(interview.question_set.questions))
        except (TypeError, ValueError):
            logging.warning('Interview %s has invalid question-set data.', interview.id)
    return []


def _interview_actual_duration(interview):
    if interview.started_at and interview.completed_at:
        elapsed = (interview.completed_at - interview.started_at).total_seconds()
        return max(1, round(elapsed / 60))
    return interview.duration_minutes


def _is_tech_job(job):
    text = ' '.join((job.title, job.job_role or '', job.description or '')).lower()
    return any(term in text for term in ('software', 'developer', 'engineer', 'data', 'devops', 'cloud', 'qa', 'test', 'technical', 'program', 'machine learning', 'frontend', 'backend', 'full stack'))

def _interview_owner(interview):
    return interview.application.job.user_id == g.user.id


def _interview_visible_to_user(interview):
    job = interview.application.job
    return g.user.role == 'admin' or job.user_id == g.user.id or job.hiring_manager_id == g.user.id

def _deliver_email(address, subject, body, notification_type):
    mail_server = current_app.config.get('MAIL_SERVER')
    if not mail_server or not address:
        current_app.logger.info('%s email was not sent because SMTP or recipient is not configured.', notification_type)
        return False
    use_tls = current_app.config.get('MAIL_USE_TLS', True)
    use_ssl = current_app.config.get('MAIL_USE_SSL', False)
    username = current_app.config.get('MAIL_USERNAME', '')
    password = current_app.config.get('MAIL_PASSWORD', '')
    if use_tls and use_ssl:
        current_app.logger.error('%s email was not sent because SMTP TLS and SSL are both enabled.', notification_type)
        return False
    if bool(username) != bool(password):
        current_app.logger.error('%s email was not sent because SMTP credentials are incomplete.', notification_type)
        return False
    if username and not (use_tls or use_ssl):
        current_app.logger.error('%s email was not sent because authenticated SMTP requires TLS.', notification_type)
        return False
    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = current_app.config.get(
        'MAIL_DEFAULT_SENDER',
        current_app.config.get('MAIL_FROM', 'no-reply@localhost'),
    )
    message['To'] = address
    message.set_content(body)
    try:
        if use_ssl:
            smtp_client = smtplib.SMTP_SSL(
                mail_server,
                current_app.config.get('MAIL_PORT', 465),
                timeout=8,
                context=ssl.create_default_context(),
            )
        else:
            smtp_client = smtplib.SMTP(
                mail_server,
                current_app.config.get('MAIL_PORT', 587),
                timeout=8,
            )
        with smtp_client as smtp:
            if use_tls:
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
        return True
    except smtplib.SMTPAuthenticationError as error:
        current_app.logger.warning(
            '%s email delivery failed: SMTP authentication rejected (code %s).',
            notification_type,
            error.smtp_code,
        )
        return False
    except (OSError, smtplib.SMTPException) as error:
        current_app.logger.warning(
            '%s email delivery failed (%s).',
            notification_type,
            type(error).__name__,
        )
        return False


def _notify_interview(interview, subject, body):
    return _deliver_email(
        interview.application.user.email,
        subject,
        body,
        'Interview',
    )


def _feedback_settings():
    settings = db.session.get(FeedbackSettings, 1)
    if settings is None:
        settings = FeedbackSettings(id=1, anonymous_enabled=False)
        db.session.add(settings)
        db.session.commit()
    return settings


def _feedback_staff_can_access(ticket):
    if g.user.role == 'admin':
        return True
    if g.user.role != 'recruiter':
        return False
    if ticket.assigned_to_id == g.user.id:
        return True
    return bool(ticket.application and ticket.application.job.user_id == g.user.id)


def _feedback_staff_query():
    query = FeedbackTicket.query
    if g.user.role == 'recruiter':
        owned_application_ids = db.session.query(Application.id).join(Job).filter(Job.user_id == g.user.id)
        query = query.filter(
            db.or_(
                FeedbackTicket.assigned_to_id == g.user.id,
                FeedbackTicket.application_id.in_(owned_application_ids),
            )
        )
    return query


def _feedback_filtered_query(query):
    category = request.args.get('category', '').strip()
    status = request.args.get('status', '').strip()
    rating = request.args.get('rating', type=int)
    date_from = request.args.get('date_from', '').strip()
    date_to = request.args.get('date_to', '').strip()
    search = request.args.get('search', '').strip()
    if category in FEEDBACK_CATEGORIES:
        query = query.filter(FeedbackTicket.category == category)
    if status in FEEDBACK_STATUSES:
        query = query.filter(FeedbackTicket.status == status)
    if rating in {1, 2, 3, 4, 5}:
        query = query.filter(FeedbackTicket.rating == rating)
    try:
        if date_from:
            query = query.filter(FeedbackTicket.created_at >= datetime.strptime(date_from, '%Y-%m-%d'))
        if date_to:
            query = query.filter(FeedbackTicket.created_at < datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1))
    except ValueError:
        flash('Use valid dates to filter feedback.', 'warning')
    if search:
        term = f'%{search}%'
        query = query.outerjoin(User, FeedbackTicket.user_id == User.id).filter(
            db.or_(
                FeedbackTicket.ticket_id.ilike(f'%{search}%'),
                db.and_(
                    FeedbackTicket.is_anonymous.is_(False),
                    db.or_(User.first_name.ilike(term), User.last_name.ilike(term)),
                ),
            )
        )
    return query.order_by(FeedbackTicket.created_at.desc())


def _feedback_metrics(tickets):
    today = datetime.utcnow().date()
    month_labels = []
    month_counts = []
    for offset in range(5, -1, -1):
        month_index = today.month - offset
        year = today.year + (month_index - 1) // 12
        month = (month_index - 1) % 12 + 1
        month_labels.append(datetime(year, month, 1).strftime('%b %Y'))
        month_counts.append(sum(1 for ticket in tickets if ticket.created_at and ticket.created_at.year == year and ticket.created_at.month == month))
    category_counts = {
        category: sum(1 for ticket in tickets if ticket.category == category)
        for category in sorted(FEEDBACK_CATEGORIES)
    }
    return {
        'total': len(tickets),
        'average_rating': round(sum(ticket.rating for ticket in tickets) / len(tickets), 1) if tickets else 0,
        'positive': sum(1 for ticket in tickets if ticket.rating >= 4),
        'neutral': sum(1 for ticket in tickets if ticket.rating == 3),
        'negative': sum(1 for ticket in tickets if ticket.rating <= 2),
        'resolved': sum(1 for ticket in tickets if ticket.status == 'Resolved'),
        'pending': sum(1 for ticket in tickets if ticket.status != 'Resolved'),
        'category_counts': category_counts,
        'month_labels': month_labels,
        'month_counts': month_counts,
    }


def _send_feedback_email(address, subject, body):
    return _deliver_email(address, subject, body, 'Feedback')


@event.listens_for(SQLAlchemySession, 'after_commit')
def _send_application_status_notifications(sqlalchemy_session):
    pending = sqlalchemy_session.info.pop('application_status_notifications', {})
    if not has_app_context():
        return
    for address, subject, body in pending.values():
        _send_feedback_email(address, subject, body)


@event.listens_for(SQLAlchemySession, 'after_rollback')
def _clear_application_status_notifications(sqlalchemy_session):
    sqlalchemy_session.info.pop('application_status_notifications', None)


def _notify_feedback_staff(ticket, update=False):
    recipients = set(User.query.filter_by(role='admin', is_active=True).with_entities(User.email).all())
    if ticket.application:
        recruiter = ticket.application.job.recruiter
        if recruiter and recruiter.is_active:
            recipients.add((recruiter.email,))
    else:
        recipients.update(User.query.filter_by(role='recruiter', is_active=True).with_entities(User.email).all())
    name = 'Anonymous student' if ticket.is_anonymous else (
        f'{ticket.student.first_name} {ticket.student.last_name}' if ticket.student else 'Student'
    )
    for (address,) in recipients:
        _send_feedback_email(
            address,
            f"{'Student updated' if update else 'New student feedback'}: {ticket.ticket_id}",
            f'{name} {"added a comment to" if update else "submitted"} {ticket.category} feedback rated {ticket.rating}/5.\n'
            f'Subject: {ticket.subject}\nTicket: {ticket.ticket_id}',
        )


def _notify_feedback_student(ticket, subject, body):
    if ticket.student and ticket.student.email:
        _send_feedback_email(ticket.student.email, subject, body)


def _feedback_attachment_path(ticket):
    if not ticket.attachment_name:
        abort(404)
    filename = os.path.basename(ticket.attachment_name)
    if filename != ticket.attachment_name or not re.fullmatch(r'[a-f0-9]{32}\.[a-z0-9]{1,8}', filename):
        abort(404)
    return filename


def _parse_interview_payload(payload, existing=None):
    required = ('application_id', 'interviewer_id', 'interview_type', 'interview_round', 'date', 'time')
    if not all(str(payload.get(key, '')).strip() for key in required):
        raise ValueError('Candidate, interviewer, round, type, date, and time are required.')
    try:
        application_id = int(payload['application_id'])
        interviewer_id = int(payload['interviewer_id'])
        duration = int(payload.get('duration_minutes', 45))
        scheduled_at = datetime.strptime(f"{payload['date']} {payload['time']}", '%Y-%m-%d %H:%M')
    except (TypeError, ValueError):
        raise ValueError('Use a valid date, time, interviewer, and duration.')
    if duration not in {15, 30, 45, 60, 90, 120}:
        raise ValueError('Duration must be 15, 30, 45, 60, 90, or 120 minutes.')
    if scheduled_at < datetime.now() - timedelta(minutes=5) and not existing:
        raise ValueError('Interview time must be in the future.')
    return application_id, interviewer_id, scheduled_at, duration

@main.before_app_request
def load_user():
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_urlsafe(32)
    if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} and not current_app.config.get('TESTING'):
        supplied_token = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token')
        expected_token = session.get('csrf_token', '')
        if not supplied_token or not hmac.compare_digest(str(supplied_token), str(expected_token)):
            abort(403, description='Invalid or missing CSRF token.')
        origin = request.headers.get('Origin')
        if origin:
            origin_url = urlparse(origin)
            if origin_url.hostname != request.host.split(':', 1)[0]:
                abort(403, description='Cross-origin request rejected.')
    user_id = session.get('user_id')
    if user_id:
        user = db.session.get(User, user_id)
        if user is None or not user.is_active:
            session.clear()
            g.user = None
        else:
            g.user = user
    else:
        g.user = None

@main.context_processor
def inject_user():
    notification_count = 0
    if g.user is not None:
        notification_count = DemoNotification.query.filter_by(
            user_id=g.user.id,
            is_read=False,
        ).count()
    return {
        'user': g.user,
        'csrf_token': session.get('csrf_token', ''),
        'demo_mode': current_app.config.get('DEMO_MODE', False),
        'demo_notification_count': notification_count,
    }


@main.after_app_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    response.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; script-src 'self' 'unsafe-inline' https://unpkg.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net "
        "https://cdnjs.cloudflare.com; font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net "
        "https://cdnjs.cloudflare.com data:; img-src 'self' data: blob:; connect-src 'self'"
    )
    if current_app.config.get('APP_ENV') == 'production':
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
    return response


def role_required(*allowed_roles):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            if g.user is None:
                flash('You need to sign in first.', 'danger')
                return redirect(url_for('main.auth'))
            if allowed_roles and g.user.role not in allowed_roles:
                flash('You do not have access to this area.', 'danger')
                if g.user.role == 'student':
                    return redirect(url_for('main.student_jobs'))
                if g.user.role == 'recruiter':
                    return redirect(url_for('main.dashboard'))
                if g.user.role == 'hiring_manager':
                    return redirect(url_for('main.hiring_manager_dashboard'))
                return redirect(url_for('main.admin_dashboard'))
            return func(*args, **kwargs)
        return wrapper
    return decorator


def api_role_required(*allowed_roles):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            if g.user is None:
                return jsonify({'error': 'Authentication required.'}), 401
            if g.user.role not in allowed_roles:
                return jsonify({'error': 'You do not have permission to access this resource.'}), 403
            return func(*args, **kwargs)
        return wrapper
    return decorator

@main.route('/health')
@main.route('/healthz')
def healthz():
    app_config = current_app.config
    production = app_config.get('APP_ENV') == 'production'
    components = {
        'flask': {'status': 'HEALTHY', 'required': True},
    }

    driver = 'unknown'
    database_host = ''
    try:
        engine = db.engine
        driver = engine.dialect.name
        database_host = (engine.url.host or '').lower()
        db.session.execute(text('SELECT 1')).scalar_one()
        components['sql_database'] = {'status': 'HEALTHY', 'driver': driver, 'required': True}
    except Exception as error:
        current_app.logger.error('Health check SQL query failed (%s).', type(error).__name__)
        components['sql_database'] = {'status': 'UNAVAILABLE', 'driver': driver, 'required': True}

    is_postgresql = driver == 'postgresql'
    postgresql_status = (
        components['sql_database']['status']
        if is_postgresql else 'NOT_CONFIGURED'
    )
    components['postgresql'] = {
        'status': postgresql_status,
        'configured': is_postgresql,
        'required': production,
    }
    is_neon = is_postgresql and database_host.endswith('.neon.tech')
    components['neon'] = {
        'status': components['sql_database']['status'] if is_neon else 'NOT_CONFIGURED',
        'configured': is_neon,
        'required': False,
    }

    if app_config.get('MONGO_URI'):
        if applications_collection is None:
            mongo_status = 'UNAVAILABLE'
        else:
            try:
                applications_collection.database.command('ping')
                mongo_status = 'HEALTHY'
            except Exception as error:
                current_app.logger.error('Health check MongoDB ping failed (%s).', type(error).__name__)
                mongo_status = 'UNAVAILABLE'
    else:
        mongo_status = 'NOT_CONFIGURED'
    components['mongodb'] = {
        'status': mongo_status,
        'configured': bool(app_config.get('MONGO_URI')),
        'required': production,
    }

    ai_configured = bool(app_config.get('API_TOKEN') and app_config.get('API_URL'))
    components['ai'] = {
        'status': 'DEGRADED' if ai_configured else 'NOT_CONFIGURED',
        'configured': ai_configured,
        'required': False,
        'probe': 'not_run',
    }
    mail_configured = bool(app_config.get('MAIL_SERVER'))
    mail_valid = (
        not (app_config.get('MAIL_USE_TLS') and app_config.get('MAIL_USE_SSL'))
        and bool(app_config.get('MAIL_USERNAME')) == bool(app_config.get('MAIL_PASSWORD'))
        and (
            not app_config.get('MAIL_USERNAME')
            or app_config.get('MAIL_USE_TLS')
            or app_config.get('MAIL_USE_SSL')
        )
    )
    components['smtp'] = {
        'status': (
            'NOT_CONFIGURED' if not mail_configured
            else 'DEGRADED' if mail_valid else 'UNAVAILABLE'
        ),
        'configured': mail_configured,
        'required': False,
        'probe': 'not_run',
    }

    secret_configured = bool(
        app_config.get('SECRET_KEY')
        and app_config.get('SECRET_KEY') != 'local-development-only-change-me'
    )
    environment_ready = (
        not production
        or (
            secret_configured
            and is_postgresql
            and mongo_status == 'HEALTHY'
            and app_config.get('STORAGE_BACKEND') == 's3'
        )
    )
    components['environment'] = {
        'status': 'HEALTHY' if environment_ready else 'UNAVAILABLE',
        'required': True,
    }
    storage_healthy = check_object_storage()
    components['object_storage'] = {
        'status': 'HEALTHY' if storage_healthy else 'UNAVAILABLE',
        'required': app_config.get('STORAGE_BACKEND') == 's3',
    }

    checks = {
        'database': 'ok' if components['sql_database']['status'] == 'HEALTHY' else 'unavailable',
        'mongodb': {
            'HEALTHY': 'ok',
            'NOT_CONFIGURED': 'not_configured',
            'UNAVAILABLE': 'unavailable',
        }[mongo_status],
        'object_storage': 'ok' if storage_healthy else 'unavailable',
    }
    required_unavailable = any(
        component.get('required') and component['status'] != 'HEALTHY'
        for component in components.values()
    )
    optional_unavailable = any(
        not component.get('required')
        and component['status'] in {'DEGRADED', 'UNAVAILABLE'}
        for component in components.values()
    )
    overall_status = 'degraded' if required_unavailable or optional_unavailable else 'ok'
    return jsonify({
        'status': overall_status,
        'checks': checks,
        'components': components,
    }), 503 if required_unavailable else 200


@main.route('/health/db')
def health_database():
    try:
        db.session.execute(text('SELECT 1')).scalar_one()
    except Exception as error:
        current_app.logger.error('SQL health check failed (%s).', type(error).__name__)
        return jsonify({'status': 'UNAVAILABLE', 'component': 'sql_database'}), 503
    return jsonify({'status': 'HEALTHY', 'component': 'sql_database'}), 200


@main.route('/media/photos/<path:filename>')
def uploaded_profile_photo(filename):
    if g.user is None:
        abort(404)
    if os.path.basename(filename) != filename:
        abort(404)
    photo = read_upload('photos', filename)
    if photo is None:
        abort(404)
    mimetype = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    return uploaded_bytes_response(photo, filename, mimetype)


@main.route('/account/resume')
def account_resume():
    if g.user is None or not g.user.cv_file:
        abort(404)
    resume = read_upload('cv', g.user.cv_file)
    if resume is None:
        abort(404)
    mimetype = mimetypes.guess_type(g.user.cv_file)[0] or 'application/octet-stream'
    return uploaded_bytes_response(resume, g.user.cv_file, mimetype)


@main.route('/')
def home():
    if g.user is None:
        return redirect(url_for('main.auth'))
    if g.user.role == 'student':
        return redirect(url_for('main.student_jobs'))
    if g.user.role == 'admin':
        return redirect(url_for('main.admin_dashboard'))
    if g.user.role == 'hiring_manager':
        return redirect(url_for('main.hiring_manager_dashboard'))
    return redirect(url_for('main.dashboard'))

@main.route('/sign', methods=['GET', 'POST'])
def auth():
    if request.method == 'POST':
        action = request.form.get('action')
        
        if action == 'signup':
            first_name = request.form.get('first_name', '').strip()
            last_name = request.form.get('last_name', '').strip()
            role = request.form.get('role', 'recruiter').strip().lower() or 'recruiter'
            if role not in {'student', 'recruiter', 'hiring_manager'}:
                flash('Administrators must be provisioned by an existing administrator.', 'danger')
                return redirect(url_for('main.auth'))
            company_name = request.form.get('company_name', '').strip() or ('Student' if role == 'student' else 'Recruiter')
            email = request.form.get('email', '').strip().lower()
            phone_number = request.form.get('phone_number', '').strip()
            birthday = request.form.get('birthday', '').strip()
            password = request.form.get('password', '')
            confirm_password = request.form.get('confirm_password', '')

            if not all((first_name, last_name, email, phone_number, birthday, password)):
                flash('Complete all required account fields.', 'danger')
                return redirect(url_for('main.auth'))
            if not _password_is_strong(password):
                flash('Password must be 12+ characters and include uppercase, lowercase, number, and symbol.', 'danger')
                return redirect(url_for('main.auth'))
            if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
                flash('Enter a valid email address.', 'danger')
                return redirect(url_for('main.auth'))

            # Validate password match
            if password != confirm_password:
                flash('Passwords do not match.', 'danger')
                return redirect(url_for('main.auth'))

            # Check if the email already exists
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                flash('An account with this email already exists.', 'danger')
                return redirect(url_for('main.auth'))

            # Create a new user
            user = User(
                first_name=first_name,
                last_name=last_name,
                company_name=company_name,
                email=email,
                phone_number=phone_number,
                birthday=birthday,
                password=generate_password_hash(password),
                role=role
            )
            db.session.add(user)
            db.session.commit()
            flash('Signup successful! You can now sign in.', 'success')
            return redirect(url_for('main.auth'))

        elif action == 'signin':
            email = request.form.get('email', '').strip().lower()
            password = request.form.get('password', '')

            if _login_is_locked(email):
                flash('Too many unsuccessful login attempts. Try again later.', 'danger')
                return redirect(url_for('main.auth'))

            user = User.query.filter_by(email=email).first()
            if user and not user.is_active:
                flash('This account has been deactivated. Contact an administrator.', 'danger')
                return redirect(url_for('main.auth'))
            password_matches = False
            if user:
                password_matches = check_password_hash(user.password, password) if user.password.startswith('scrypt:') or user.password.startswith('pbkdf2:') else user.password == password
                if password_matches and not user.password.startswith(('scrypt:', 'pbkdf2:')):
                    user.password = generate_password_hash(password)
                    db.session.commit()
            if user and password_matches:
                _clear_login_attempts(email)
                session['user_id'] = user.id
                flash('Signin successful!', 'success')
                role = getattr(user, 'role', 'recruiter')
                if role == 'student':
                    return redirect(url_for('main.student_dashboard'))
                if role == 'admin':
                    return redirect(url_for('main.admin_dashboard'))
                if role == 'hiring_manager':
                    return redirect(url_for('main.hiring_manager_dashboard'))
                return redirect(url_for('main.dashboard'))
            else:
                _record_login_failure(email)
                flash('Invalid email or password.', 'danger')
                return redirect(url_for('main.auth'))

    return render_template('sign.html')

@main.route('/logout', methods=['GET', 'POST'])
def logout():
    session.clear()
    flash('You have been logged out.', 'success')
    return redirect(url_for('main.auth'))


def _password_reset_serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt='smartrecruit-password-reset')


@main.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        user = User.query.filter_by(email=email).first() if email else None
        if user and user.is_active and current_app.config.get('MAIL_SERVER'):
            token = _password_reset_serializer().dumps({'user_id': user.id})
            reset_url = url_for('main.reset_password', token=token, _external=True)
            sent = _send_feedback_email(
                user.email,
                'Reset your SmartRecruit password',
                f'Use this secure link to reset your password:\n\n{reset_url}\n\nThe link expires in one hour.',
            )
            if not sent:
                flash('Password reset email could not be delivered right now.', 'danger')
            else:
                flash('If an account matches that email, password reset instructions have been sent.', 'success')
        else:
            flash('If an account matches that email, password reset instructions have been sent.', 'success')
        return redirect(url_for('main.forgot_password'))
    return render_template('forgot_password.html')


@main.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    try:
        payload = _password_reset_serializer().loads(token, max_age=3600)
        user = db.session.get(User, int(payload.get('user_id', 0)))
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        flash('This password reset link is invalid or has expired.', 'danger')
        return redirect(url_for('main.forgot_password'))
    if user is None or not user.is_active:
        flash('This password reset link is invalid.', 'danger')
        return redirect(url_for('main.forgot_password'))
    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        if not _password_is_strong(password):
            flash('Password must be 12+ characters and include uppercase, lowercase, number, and symbol.', 'danger')
            return redirect(url_for('main.reset_password', token=token))
        if password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return redirect(url_for('main.reset_password', token=token))
        user.password = generate_password_hash(password)
        db.session.commit()
        session.clear()
        flash('Your password was updated. Please sign in.', 'success')
        return redirect(url_for('main.auth'))
    return render_template('reset_password.html')

@main.route('/recruiter')
@role_required('recruiter')
def recruiter_dashboard():
    return redirect(url_for('main.dashboard'))

@main.route('/admin')
@role_required('admin')
def admin_dashboard():
    section = request.args.get('section', 'overview')
    search = request.args.get('search', '').strip()
    user_type = request.args.get('user_type', 'all')
    edit_user_id = request.args.get('edit_user_id', type=int)
    users_query = User.query
    if user_type in {'student', 'recruiter', 'hiring_manager', 'admin'}:
        users_query = users_query.filter_by(role=user_type)
    if search:
        term = f'%{search}%'
        users_query = users_query.filter(db.or_(User.first_name.ilike(term), User.last_name.ilike(term), User.email.ilike(term)))
    users = users_query.order_by(User.created_at.desc()).all()
    jobs = Job.query.order_by(Job.date_posted.desc()).all()
    interviews = Interview.query.join(Application).join(Job).order_by(Interview.created_at.desc()).all()
    today = datetime.utcnow().date()
    applications = Application.query.all()
    completed_today = sum(1 for item in interviews if item.completed_at and item.completed_at.date() == today)
    pending_access = sum(1 for item in applications if _interview_access_value(item) == 'pending')
    pipeline = {
        'applications': len(applications),
        'screened': sum(1 for item in applications if item.ai_score and item.ai_score > 0),
        'interviews': sum(1 for item in interviews if item.status == 'Completed'),
    }
    admin_stats = {
        'total_users': User.query.count(),
        'total_recruiters': User.query.filter_by(role='recruiter').count(),
        'total_students': User.query.filter_by(role='student').count(),
        'total_jobs': len(jobs),
        'total_applications': len(applications),
        'active_jobs': sum(1 for job in jobs if job.is_open),
        'shortlisted': sum(1 for item in applications if item.status in {'Shortlisted', 'Next Round'}),
        'hired': sum(1 for item in applications if item.status == 'Accepted'),
    }
    now = datetime.utcnow()
    trend_months = []
    for offset in range(5, -1, -1):
        month_index = now.month - offset
        year = now.year + (month_index - 1) // 12
        month = (month_index - 1) % 12 + 1
        trend_months.append((f'{year}-{month:02d}', datetime(year, month, 1).strftime('%b %Y')))

    def monthly_counts(records, date_attribute):
        counts_by_month = {key: 0 for key, _ in trend_months}
        for record in records:
            record_date = getattr(record, date_attribute, None)
            if record_date:
                month_key = record_date.strftime('%Y-%m')
                if month_key in counts_by_month:
                    counts_by_month[month_key] += 1
        return [counts_by_month[key] for key, _ in trend_months]

    admin_trends = {
        'labels': [label for _, label in trend_months],
        'registrations': monthly_counts(User.query.all(), 'created_at'),
        'jobs': monthly_counts(jobs, 'date_posted'),
        'applications': monthly_counts(applications, 'timestamp'),
        'hires': monthly_counts([item for item in applications if item.status == 'Accepted'], 'timestamp'),
    }
    admin_rates = {
        'screening': round(pipeline['screened'] / pipeline['applications'] * 100) if pipeline['applications'] else 0,
        'interviews': round(pipeline['interviews'] / pipeline['applications'] * 100) if pipeline['applications'] else 0,
        'hiring': round(admin_stats['hired'] / pipeline['applications'] * 100) if pipeline['applications'] else 0,
    }
    deployment_status = None
    if section == 'deployment':
        from .deployment_status import get_deployment_status

        deployment_status = get_deployment_status()
    return render_template('admin_dashboard.html', section=section, users=users, jobs=jobs, interviews=interviews,
                           recruiters=User.query.filter_by(role='recruiter', is_active=True).order_by(User.first_name).all(),
                           edit_user=db.session.get(User, edit_user_id) if edit_user_id else None,
                           total_candidates=User.query.filter_by(role='student').count(),
                           total_recruiters=User.query.filter_by(role='recruiter').count(),
                           active_jobs=Job.query.filter_by(is_open=True).count(),
                           completed_today=completed_today, pending_access=pending_access,
                           pipeline=pipeline, admin_stats=admin_stats, admin_trends=admin_trends,
                           admin_rates=admin_rates, search=search, user_type=user_type,
                           deployment_status=deployment_status)


def _admin_user_or_404(user_id):
    return get_model_or_404(User, user_id)


@main.route('/admin/users/save', methods=['POST'])
@role_required('admin')
def admin_save_user():
    user_id = request.form.get('user_id', '').strip()
    user = _admin_user_or_404(int(user_id)) if user_id else User()
    required = ('first_name', 'last_name', 'email', 'phone_number', 'birthday')
    if any(not request.form.get(field, '').strip() for field in required):
        flash('First name, last name, email, phone, and birthday are required.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='users'))
    user.first_name = request.form['first_name'].strip()
    user.last_name = request.form['last_name'].strip()
    user.email = request.form['email'].strip()
    user.phone_number = request.form['phone_number'].strip()
    user.birthday = request.form['birthday'].strip()
    user.company_name = request.form.get('company_name', '').strip() or ('Student' if request.form.get('role') == 'student' else 'Recruiter')
    user.role = request.form.get('role', 'student').strip()
    if user.role not in {'student', 'recruiter', 'hiring_manager', 'admin'}:
        flash('Choose a valid user role.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='users'))
    existing = User.query.filter(User.email == user.email, User.id != getattr(user, 'id', 0)).first()
    if existing:
        flash('Another account already uses this email.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='users'))
    new_password = request.form.get('password', '')
    if not user_id and not _password_is_strong(new_password):
        flash('A new user password must be 12+ characters and include uppercase, lowercase, number, and symbol.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='users'))
    if new_password and not _password_is_strong(new_password):
        flash('Password must be 12+ characters and include uppercase, lowercase, number, and symbol.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='users'))
    if new_password:
        user.password = generate_password_hash(new_password)
    user.is_active = True
    if user.role != 'hiring_manager' and getattr(user, 'id', None):
        Job.query.filter_by(hiring_manager_id=user.id).update({'hiring_manager_id': None})
    if not user_id:
        db.session.add(user)
    db.session.commit()
    flash('User saved successfully.', 'success')
    return redirect(url_for('main.admin_dashboard', section='users'))


@main.route('/admin/users/<int:user_id>/toggle', methods=['POST'])
@role_required('admin')
def admin_toggle_user(user_id):
    user = _admin_user_or_404(user_id)
    if user.id == g.user.id:
        flash('You cannot deactivate your own admin account.', 'warning')
    else:
        user.is_active = not user.is_active
        db.session.commit()
        flash(f"{user.first_name} {user.last_name} is now {'active' if user.is_active else 'deactivated'}.", 'success')
    return redirect(url_for('main.admin_dashboard', section='users'))


@main.route('/admin/users/<int:user_id>/role', methods=['POST'])
@role_required('admin')
def admin_update_role(user_id):
    user = _admin_user_or_404(user_id)
    role = request.form.get('role', '').strip().lower()
    if role not in {'student', 'recruiter', 'hiring_manager', 'admin'}:
        flash('Invalid role selected.', 'danger')
    elif user.id == g.user.id and role != 'admin':
        flash('You cannot demote your own admin account.', 'warning')
    else:
        user.role = role
        if role != 'hiring_manager':
            Job.query.filter_by(hiring_manager_id=user.id).update({'hiring_manager_id': None})
        db.session.commit()
        flash('User role updated.', 'success')
    return redirect(url_for('main.admin_dashboard', section='users'))


@main.route('/admin/users/<int:user_id>/delete', methods=['POST'])
@role_required('admin')
def admin_delete_user(user_id):
    user = _admin_user_or_404(user_id)
    if user.id == g.user.id:
        flash('You cannot delete your own admin account.', 'warning')
        return redirect(url_for('main.admin_dashboard', section='users'))
    Job.query.filter_by(hiring_manager_id=user.id).update({'hiring_manager_id': None})
    FeedbackTicket.query.filter_by(user_id=user.id).update({'user_id': None})
    FeedbackTicket.query.filter_by(assigned_to_id=user.id).update({'assigned_to_id': None})
    FeedbackResponse.query.filter_by(author_id=user.id).update({'author_id': None})
    applications = Application.query.filter_by(user_id=user.id).all()
    for application in applications:
        FeedbackTicket.query.filter_by(application_id=application.id).update({'application_id': None})
        Interview.query.filter_by(application_id=application.id).delete(synchronize_session=False)
        db.session.delete(application)
    for job in Job.query.filter_by(user_id=user.id).all():
        job_applications = Application.query.filter_by(job_id=job.id).all()
        for application in job_applications:
            FeedbackTicket.query.filter_by(application_id=application.id).update({'application_id': None})
            Interview.query.filter_by(application_id=application.id).delete(synchronize_session=False)
            db.session.delete(application)
        InterviewQuestionSet.query.filter_by(job_id=job.id).delete(synchronize_session=False)
        db.session.delete(job)
    db.session.delete(user)
    db.session.commit()
    flash('User and directly owned records deleted.', 'success')
    return redirect(url_for('main.admin_dashboard', section='users'))


@main.route('/admin/applications/<int:application_id>/access', methods=['POST'])
@role_required('admin')
def admin_application_access(application_id):
    application = get_model_or_404(Application, application_id)
    action = request.form.get('action', 'pending')
    application.interview_access = action if action in {'pending', 'granted', 'completed'} else 'pending'
    if action == 'reset':
        application.interview_access = 'pending'
        for interview in application.interviews:
            interview.status = 'Revoked'
            interview.completed_at = None
            interview.responses = None
            interview.ai_scores = None
            interview.overall_score = None
    db.session.commit()
    flash('Interview access updated.', 'success')
    return redirect(url_for('main.admin_dashboard', section='interviews'))


@main.route('/admin/applications/<int:application_id>/reassign', methods=['POST'])
@role_required('admin')
def admin_reassign_application(application_id):
    application = get_model_or_404(Application, application_id)
    job_id = request.form.get('job_id', type=int)
    recruiter_id = request.form.get('recruiter_id', type=int)
    if job_id is None or recruiter_id is None:
        flash('Choose a job and its assigned recruiter.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='interviews'))
    job = db.session.get(Job, job_id)
    recruiter = User.query.filter_by(
        id=recruiter_id, role='recruiter', is_active=True
    ).first()
    if job is None or recruiter is None or job.user_id != recruiter.id:
        flash('Choose an active recruiter who owns the selected job.', 'danger')
        return redirect(url_for('main.admin_dashboard', section='interviews'))
    application.job_id = job.id
    for interview in application.interviews:
        interview.interviewer_id = recruiter.id
    db.session.commit()
    flash('Candidate assignment updated.', 'success')
    return redirect(url_for('main.admin_dashboard', section='interviews'))


@main.route('/admin/jobs/<int:job_id>/action', methods=['POST'])
@role_required('admin')
def admin_job_action(job_id):
    job = get_model_or_404(Job, job_id)
    action = request.form.get('action')
    if action == 'toggle':
        job.is_open = not job.is_open
    elif action == 'delete':
        applications = Application.query.filter_by(job_id=job.id).all()
        for application in applications:
            Interview.query.filter_by(application_id=application.id).delete(synchronize_session=False)
            db.session.delete(application)
        InterviewQuestionSet.query.filter_by(job_id=job.id).delete(synchronize_session=False)
        db.session.delete(job)
    elif action == 'edit':
        job.title = request.form.get('title', job.title).strip() or job.title
        job.location = request.form.get('location', job.location).strip() or job.location
        job.description = request.form.get('description', job.description).strip() or job.description
        job.salary = request.form.get('salary', job.salary).strip() or job.salary
    db.session.commit()
    flash('Job updated successfully.', 'success')
    return redirect(url_for('main.admin_dashboard', section='jobs'))

@main.route('/student')
@role_required('student')
def student_dashboard():
    applications = Application.query.join(Job).filter(Application.user_id == g.user.id).order_by(Application.timestamp.desc()).all()
    jobs = Job.query.filter_by(is_open=True).order_by(Job.date_posted.desc()).limit(3).all()
    scheduled_interviews = (Interview.query.join(Application)
                            .filter(Application.user_id == g.user.id,
                                    Interview.status.in_({'Scheduled', 'Rescheduled'}))
                            .count())
    feedback_tickets = FeedbackTicket.query.filter_by(user_id=g.user.id).all()
    counts = {
        'Total': len(applications),
        'Applied': sum(1 for item in applications if item.status == 'Applied'),
        'Shortlisted': sum(1 for item in applications if item.status in {'Shortlisted', 'Next Round'}),
        'Interview': scheduled_interviews,
        'Rejected': sum(1 for item in applications if item.status == 'Rejected'),
    }
    feedback_counts = {
        'total': len(feedback_tickets),
        'pending': sum(1 for ticket in feedback_tickets if ticket.status != 'Resolved'),
        'resolved': sum(1 for ticket in feedback_tickets if ticket.status == 'Resolved'),
    }
    profile_values = (g.user.bio, g.user.skills, g.user.education, g.user.cv_file, g.user.profile_photo)
    completeness = round(sum(bool(value) for value in profile_values) / len(profile_values) * 100)
    return render_template('student_dashboard.html', applications=applications[:5], recommended_jobs=jobs, counts=counts, completeness=completeness, feedback_counts=feedback_counts)

@main.route('/student/jobs')
@role_required('student')
def student_jobs():
    query = Job.query.filter_by(is_open=True)
    search_term = request.args.get('search', '').strip()
    role_filter = request.args.get('role', '').strip()
    location_filter = request.args.get('location', '').strip()
    type_filter = request.args.get('job_type', '').strip()
    experience_filter = request.args.get('experience', '').strip()
    posted_filter = request.args.get('posted', '').strip()
    salary_min = request.args.get('salary_min', type=float)
    salary_max = request.args.get('salary_max', type=float)

    if search_term:
        query = query.filter(db.or_(Job.title.ilike(f'%{search_term}%'), Job.description.ilike(f'%{search_term}%')))
    if role_filter:
        query = query.filter(Job.job_role.ilike(f'%{role_filter}%'))
    if location_filter:
        query = query.filter(Job.location.ilike(f'%{location_filter}%'))
    if type_filter:
        query = query.filter(Job.job_type.ilike(f'%{type_filter}%'))
    if experience_filter:
        query = query.filter(Job.experience.ilike(f'%{experience_filter}%'))
    if posted_filter:
        cutoff = datetime.utcnow() - timedelta(days=int(posted_filter))
        query = query.filter(Job.date_posted >= cutoff)

    sort = request.args.get('sort', 'newest').strip()
    jobs = query.order_by(Job.salary.desc(), Job.date_posted.desc()).all() if sort == 'salary' else query.order_by(Job.date_posted.desc()).all()
    if salary_min is not None or salary_max is not None:
        def salary_matches(job):
            numbers = [float(number) for number in re.findall(r'\d+(?:\.\d+)?', job.salary or '')]
            return numbers and (salary_min is None or max(numbers) >= salary_min) and (salary_max is None or min(numbers) <= salary_max)
        jobs = [job for job in jobs if salary_matches(job)]
    applied_job_ids = {item.job_id for item in Application.query.filter_by(user_id=g.user.id).all()}
    saved_job_ids = {item.job_id for item in SavedJob.query.filter_by(user_id=g.user.id).all()}
    profile_terms = set(re.findall(r'[a-zA-Z][a-zA-Z+#.-]{2,}', ((g.user.skills or '') + ' ' + (g.user.bio or '')).lower()))
    match_scores = {}
    for job in jobs:
        job_terms = set(re.findall(r'[a-zA-Z][a-zA-Z+#.-]{2,}', job.description.lower()))
        overlap = len(profile_terms & job_terms)
        match_scores[job.id] = round(min(100, overlap / max(len(job_terms), 1) * 100)) if profile_terms else 0
    page = request.args.get('page', 1, type=int)
    per_page = 12
    page = max(page, 1)
    total_jobs = len(jobs)
    jobs_page = jobs[(page - 1) * per_page:page * per_page]
    total_pages = max(1, (total_jobs + per_page - 1) // per_page)
    page = min(page, total_pages)
    jobs_page = jobs[(page - 1) * per_page:page * per_page]
    return render_template(
        'student_jobs.html',
        jobs=jobs_page,
        filters=request.args,
        applied_job_ids=applied_job_ids,
        saved_job_ids=saved_job_ids,
        match_scores=match_scores,
        result_count=len(jobs),
        page=page,
        total_pages=total_pages,
    )


@main.route('/student/jobs/<int:job_id>/save', methods=['POST'])
@role_required('student')
def toggle_saved_job(job_id):
    job = db.session.get(Job, job_id)
    if job is None:
        abort(404)
    saved = SavedJob.query.filter_by(user_id=g.user.id, job_id=job_id).first()
    if saved:
        db.session.delete(saved)
        message = 'Job removed from saved opportunities.'
    else:
        db.session.add(SavedJob(user_id=g.user.id, job_id=job_id))
        message = 'Job saved to your opportunities.'
    db.session.commit()
    flash(message, 'success')
    return redirect(request.referrer or url_for('main.student_jobs'))

@main.route('/student/job/<int:job_id>')
@role_required('student')
def student_job_detail(job_id):
    job = get_model_or_404(Job, job_id)
    return render_template('student_job_detail.html', job=job)

@main.route('/student/apply/<int:job_id>', methods=['GET', 'POST'])
@role_required('student')
def student_apply(job_id):
    job = get_model_or_404(Job, job_id)
    if not job.is_open:
        flash('This job is no longer accepting applications.', 'warning')
        return redirect(url_for('main.student_job_detail', job_id=job.id))
    if request.method == 'POST':
        existing = Application.query.filter_by(user_id=g.user.id, job_id=job.id).first()
        if existing:
            flash('You have already applied for this job.', 'info')
            return redirect(url_for('main.student_applications'))

        resume_file = request.files.get('resume')
        cover_note = request.form.get('cover_note', '').strip()

        if resume_file and resume_file.filename:
            extension = os.path.splitext(resume_file.filename)[1].lower()
            if extension not in {'.pdf', '.txt', '.doc', '.docx'}:
                flash('Please upload a PDF, DOC, DOCX, or TXT resume.', 'danger')
                return redirect(url_for('main.student_apply', job_id=job.id))
            filename = secure_filename(resume_file.filename)
            submitted_resume = f"student_{g.user.id}_{uuid.uuid4().hex}_{filename}"
            save_upload('cv', submitted_resume, resume_file)
            resume_content = read_upload('cv', submitted_resume)
            if resume_content is None:
                flash('The uploaded resume could not be read. Please try again.', 'danger')
                return redirect(url_for('main.student_apply', job_id=job.id))
            resume_text = extract_resume_text(BytesIO(resume_content), submitted_resume)
        else:
            if not g.user.cv_file:
                flash('Please upload or select a resume before applying.', 'danger')
                return redirect(url_for('main.student_apply', job_id=job.id))
            resume_content = read_upload('cv', g.user.cv_file)
            if resume_content is None:
                flash('Saved resume not found. Please upload again.', 'danger')
                return redirect(url_for('main.student_apply', job_id=job.id))
            submitted_resume = g.user.cv_file
            resume_text = extract_resume_text(BytesIO(resume_content), submitted_resume)

        match, ai_score = evaluate_cv(resume_text, job.description)
        if not match:
            flash(f'Your profile is not a strong match yet. Resume match score: {ai_score:.2f}', 'warning')

        application = Application(
            user_id=g.user.id,
            job_id=job.id,
            cover_note=cover_note or '',
            submitted_resume=submitted_resume,
            ai_score=float(ai_score),
            message=str(ai_score),
            status='Applied',
            status_history=json.dumps([{'status': 'Applied', 'timestamp': datetime.utcnow().isoformat()}])
        )
        db.session.add(application)
        application_recipients = {job.user_id}
        if job.hiring_manager_id is not None:
            application_recipients.add(job.hiring_manager_id)
        for recipient_id in application_recipients:
            recipient = db.session.get(User, recipient_id)
            if recipient is not None:
                db.session.add(DemoNotification(
                    user_id=recipient.id,
                    title='New candidate application',
                    message=f'{g.user.first_name} {g.user.last_name} applied for {job.title}.',
                    notification_type='application',
                    is_demo=bool(recipient.is_demo),
                ))
        db.session.commit()

        mongo_safe_insert({
            'application_id': str(application.id),
            'user_id': str(g.user.id),
            'job_id': str(job.id),
            'status': application.status,
            'ai_score': float(ai_score),
            'cover_note': cover_note,
            'match_source': 'resume_similarity',
        })

        flash('Application submitted successfully! Your recruiter can now view the resume match score.', 'success')
        return redirect(url_for('main.student_applications'))

    return render_template('student_apply.html', job=job)

@main.route('/student/applications')
@role_required('student')
def student_applications():
    query = Application.query.join(Job).filter(Application.user_id == g.user.id)
    status_filter = request.args.get('status', '').strip()
    if status_filter in APPLICATION_STATUSES:
        if status_filter == 'Offered':
            query = query.filter(db.or_(Application.status == 'Offered', Application.status == 'Accepted'))
        elif status_filter == 'Under Review':
            query = query.filter(db.or_(Application.status == 'Under Review', Application.status == 'Pending'))
        else:
            query = query.filter(Application.status == status_filter)
    sort = request.args.get('sort', 'date')
    if sort == 'score':
        query = query.order_by(Application.ai_score.desc(), Application.timestamp.desc())
    elif sort == 'status':
        query = query.order_by(Application.status.asc(), Application.timestamp.desc())
    else:
        sort = 'date'
        query = query.order_by(Application.timestamp.desc())
    pagination = query.paginate(
        page=request.args.get('page', 1, type=int),
        per_page=12,
        error_out=False,
    )
    return render_template('student_applications.html', applications=pagination.items, pagination=pagination, status_options=sorted(APPLICATION_STATUSES), selected_status=status_filter, selected_sort=sort)


@main.route('/student/interviews')
@role_required('student')
def student_interviews():
    interviews = (Interview.query.join(Application)
                  .filter(Application.user_id == g.user.id, Interview.question_set_id.isnot(None))
                  .order_by(Interview.scheduled_at.desc(), Interview.created_at.desc()).all())
    reports = {}
    for interview in interviews:
        try:
            reports[interview.id] = json.loads(interview.evaluation_report or '{}')
        except (TypeError, ValueError):
            reports[interview.id] = {}
    return render_template('student_interviews.html', interviews=interviews, reports=reports)


@main.route('/student/feedback', methods=['GET', 'POST'])
@role_required('student')
def student_feedback():
    settings = _feedback_settings()
    applications = (Application.query.join(Job)
                    .filter(Application.user_id == g.user.id)
                    .order_by(Application.timestamp.desc()).all())
    if request.method == 'POST':
        category = request.form.get('category', '').strip()
        subject = request.form.get('subject', '').strip()
        details = request.form.get('details', '').strip()
        rating = request.form.get('rating', type=int)
        application_value = request.form.get('application_id', '').strip()
        application = None
        if application_value:
            if not re.fullmatch(r'\d{1,10}', application_value):
                flash('Choose one of your applications or leave it blank.', 'danger')
                return redirect(url_for('main.student_feedback'))
            application = Application.query.filter_by(
                id=int(application_value),
                user_id=g.user.id,
            ).first()
            if application is None:
                flash('Choose one of your applications or leave it blank.', 'danger')
                return redirect(url_for('main.student_feedback'))
        if category not in FEEDBACK_CATEGORIES:
            flash('Choose a feedback category.', 'danger')
            return redirect(url_for('main.student_feedback'))
        if rating not in {1, 2, 3, 4, 5}:
            flash('Select a rating from 1 to 5 stars.', 'danger')
            return redirect(url_for('main.student_feedback'))
        if not subject or len(subject) > 160 or len(details) < 10 or len(details) > 5000:
            flash('Enter a subject (up to 160 characters) and feedback between 10 and 5,000 characters.', 'danger')
            return redirect(url_for('main.student_feedback'))
        anonymous_requested = request.form.get('is_anonymous') == 'on'
        if anonymous_requested and not settings.anonymous_enabled:
            flash('Anonymous feedback is not currently enabled.', 'danger')
            return redirect(url_for('main.student_feedback'))
        sentiment_requested = request.form.get('sentiment_opt_in') == 'on'
        if sentiment_requested and not (
            current_app.config.get('FEEDBACK_AI_SENTIMENT_ENABLED')
            and current_app.config.get('API_TOKEN')
        ):
            flash('AI sentiment analysis is not currently available.', 'warning')
            return redirect(url_for('main.student_feedback'))

        upload = request.files.get('attachment')
        attachment_name = None
        if upload and upload.filename:
            safe_name = secure_filename(upload.filename)
            extension = safe_name.rsplit('.', 1)[-1].lower() if '.' in safe_name else ''
            if not safe_name or extension not in FEEDBACK_ATTACHMENT_EXTENSIONS:
                flash('Attach a PDF, PNG, JPG, WEBP, or TXT file.', 'danger')
                return redirect(url_for('main.student_feedback'))
            file_bytes = upload.stream.read(current_app.config['FEEDBACK_MAX_ATTACHMENT_BYTES'] + 1)
            if len(file_bytes) > current_app.config['FEEDBACK_MAX_ATTACHMENT_BYTES']:
                flash('Attachments must be 5 MB or smaller.', 'danger')
                return redirect(url_for('main.student_feedback'))
            attachment_name = f'{uuid.uuid4().hex}.{extension}'
            save_upload('feedback', attachment_name, file_bytes, f'application/{extension}')

        ticket = FeedbackTicket(
            user_id=g.user.id,
            application_id=application.id if application else None,
            category=category,
            rating=rating,
            subject=subject,
            details=details,
            is_anonymous=anonymous_requested,
            sentiment_opt_in=sentiment_requested,
            attachment_name=attachment_name,
        )
        db.session.add(ticket)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            if attachment_name:
                delete_upload('feedback', attachment_name)
            current_app.logger.exception('Could not save student feedback.')
            flash('We could not save your feedback right now. Please try again.', 'danger')
            return redirect(url_for('main.student_feedback'))
        if sentiment_requested:
            ticket.sentiment_label = analyze_feedback_sentiment(category, subject, details)
            try:
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                current_app.logger.exception('Could not save optional feedback sentiment for ticket %s.', ticket.ticket_id)
        _notify_feedback_staff(ticket)
        _notify_feedback_student(
            ticket,
            f'Feedback received: {ticket.ticket_id}',
            f'Your feedback has been received. Your ticket ID is {ticket.ticket_id}. '
            'You can follow its status and replies in Feedback & Support.',
        )
        flash(f'Feedback submitted successfully. Your ticket ID is {ticket.ticket_id}.', 'success')
        return redirect(url_for('main.student_feedback'))

    tickets = (FeedbackTicket.query.filter_by(user_id=g.user.id)
               .order_by(FeedbackTicket.created_at.desc()).all())
    feedback_counts = {
        'total': len(tickets),
        'pending': sum(1 for ticket in tickets if ticket.status != 'Resolved'),
        'resolved': sum(1 for ticket in tickets if ticket.status == 'Resolved'),
    }
    return render_template(
        'student_feedback.html',
        tickets=tickets,
        applications=applications,
        applications_json={str(item.id): item.job.title for item in applications},
        feedback_counts=feedback_counts,
        categories=sorted(FEEDBACK_CATEGORIES),
        anonymous_enabled=settings.anonymous_enabled,
        sentiment_enabled=(
            current_app.config.get('FEEDBACK_AI_SENTIMENT_ENABLED')
            and current_app.config.get('API_TOKEN')
        ),
    )


@main.route('/student/feedback/<int:feedback_id>', methods=['GET', 'POST'])
@role_required('student')
def student_feedback_ticket(feedback_id):
    ticket = get_model_or_404(FeedbackTicket, feedback_id)
    if ticket.user_id != g.user.id:
        abort(404)
    if request.method == 'POST':
        if ticket.status == 'Resolved':
            flash('This ticket is resolved and cannot accept additional comments.', 'warning')
            return redirect(url_for('main.student_feedback_ticket', feedback_id=ticket.id))
        body = request.form.get('body', '').strip()
        if not body or len(body) > 5000:
            flash('Enter a comment of up to 5,000 characters.', 'danger')
            return redirect(url_for('main.student_feedback_ticket', feedback_id=ticket.id))
        db.session.add(FeedbackResponse(ticket_id=ticket.id, author_id=g.user.id, body=body))
        ticket.updated_at = datetime.utcnow()
        db.session.commit()
        _notify_feedback_staff(ticket, update=True)
        flash('Your comment was added to the ticket.', 'success')
        return redirect(url_for('main.student_feedback_ticket', feedback_id=ticket.id))
    responses = [response for response in ticket.responses if not response.is_internal]
    return render_template('feedback_ticket.html', ticket=ticket, responses=responses, is_staff=False)


@main.route('/feedback/<int:feedback_id>/attachment')
@role_required('student', 'recruiter', 'admin')
def feedback_attachment(feedback_id):
    ticket = get_model_or_404(FeedbackTicket, feedback_id)
    if g.user.role == 'student':
        if ticket.user_id != g.user.id:
            abort(404)
    elif not _feedback_staff_can_access(ticket):
        abort(404)
    filename = _feedback_attachment_path(ticket)
    attachment = read_upload('feedback', filename)
    if attachment is None:
        abort(404)
    extension = ticket.attachment_name.rsplit('.', 1)[-1]
    return uploaded_bytes_response(
        attachment, f'{ticket.ticket_id}-attachment.{extension}',
        'application/octet-stream', as_attachment=True,
    )


@main.route('/staff/feedback', methods=['GET'])
@role_required('admin', 'recruiter')
def staff_feedback():
    query = _feedback_filtered_query(_feedback_staff_query())
    tickets = query.all()
    accessible_tickets = _feedback_staff_query().all()
    staff = (User.query.filter(User.role.in_({'admin', 'recruiter'}), User.is_active.is_(True))
             .order_by(User.first_name.asc(), User.last_name.asc()).all()) if g.user.role == 'admin' else [g.user]
    return render_template(
        'staff_feedback.html',
        tickets=tickets,
        metrics=_feedback_metrics(accessible_tickets),
        categories=sorted(FEEDBACK_CATEGORIES),
        statuses=sorted(FEEDBACK_STATUSES),
        filters=request.args,
        staff=staff,
        anonymous_enabled=_feedback_settings().anonymous_enabled,
    )


@main.route('/staff/feedback/<int:feedback_id>')
@role_required('admin', 'recruiter')
def staff_feedback_ticket(feedback_id):
    ticket = get_model_or_404(FeedbackTicket, feedback_id)
    if not _feedback_staff_can_access(ticket):
        abort(404)
    staff = (User.query.filter(User.role.in_({'admin', 'recruiter'}), User.is_active.is_(True))
             .order_by(User.first_name.asc(), User.last_name.asc()).all()) if g.user.role == 'admin' else [g.user]
    return render_template('feedback_ticket.html', ticket=ticket, responses=ticket.responses, is_staff=True, staff=staff)


@main.route('/staff/feedback/<int:feedback_id>/update', methods=['POST'])
@role_required('admin', 'recruiter')
def update_feedback_ticket(feedback_id):
    ticket = get_model_or_404(FeedbackTicket, feedback_id)
    if not _feedback_staff_can_access(ticket):
        abort(404)
    action = request.form.get('action', '').strip()
    if action == 'update':
        status = request.form.get('status', '').strip()
        assignee_value = request.form.get('assigned_to_id', '').strip()
        if status not in FEEDBACK_STATUSES:
            flash('Choose a valid ticket status.', 'danger')
            return redirect(url_for('main.staff_feedback_ticket', feedback_id=ticket.id))
        if g.user.role == 'recruiter':
            if assignee_value not in {'', str(g.user.id)}:
                abort(403)
            if assignee_value == str(g.user.id):
                ticket.assigned_to_id = g.user.id
            elif ticket.assigned_to_id == g.user.id:
                ticket.assigned_to_id = None
        elif assignee_value:
            assignee = User.query.filter(
                User.id == (int(assignee_value) if assignee_value.isdigit() else -1),
                User.role.in_({'admin', 'recruiter'}),
                User.is_active.is_(True),
            ).first()
            if not assignee:
                flash('Choose an active administrator or recruiter.', 'danger')
                return redirect(url_for('main.staff_feedback_ticket', feedback_id=ticket.id))
            ticket.assigned_to_id = assignee.id
        else:
            ticket.assigned_to_id = None
        was_resolved = ticket.status == 'Resolved'
        ticket.status = status
        ticket.resolved_at = datetime.utcnow() if status == 'Resolved' else None
        ticket.updated_at = datetime.utcnow()
        db.session.commit()
        if status == 'Resolved' and not was_resolved:
            _notify_feedback_student(
                ticket,
                f'Feedback ticket resolved: {ticket.ticket_id}',
                f'Your feedback ticket {ticket.ticket_id} has been marked as resolved. '
                'Sign in to Feedback & Support to review the ticket.',
            )
        flash('Feedback ticket updated.', 'success')
    elif action in {'reply', 'internal_note'}:
        body = request.form.get('body', '').strip()
        if not body or len(body) > 5000:
            flash('Enter a response of up to 5,000 characters.', 'danger')
            return redirect(url_for('main.staff_feedback_ticket', feedback_id=ticket.id))
        if ticket.status == 'Resolved' and action == 'reply':
            flash('Reopen the ticket before sending a public reply.', 'warning')
            return redirect(url_for('main.staff_feedback_ticket', feedback_id=ticket.id))
        internal = action == 'internal_note'
        db.session.add(FeedbackResponse(
            ticket_id=ticket.id,
            author_id=g.user.id,
            body=body,
            is_internal=internal,
        ))
        ticket.updated_at = datetime.utcnow()
        db.session.commit()
        if not internal:
            _notify_feedback_student(
                ticket,
                f'New response to feedback ticket {ticket.ticket_id}',
                f'The recruitment team responded to your ticket {ticket.ticket_id}. '
                'Sign in to Feedback & Support to read the response.',
            )
        flash('Internal note saved.' if internal else 'Reply sent to the student.', 'success')
    else:
        abort(400)
    return redirect(url_for('main.staff_feedback_ticket', feedback_id=ticket.id))


@main.route('/staff/feedback/export.csv')
@role_required('admin', 'recruiter')
def export_feedback_csv():
    tickets = _feedback_filtered_query(_feedback_staff_query()).all()
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Ticket ID', 'Student', 'Email', 'Category', 'Rating', 'Subject', 'Details', 'Application ID', 'Job', 'Status', 'Assigned To', 'Submitted At', 'Resolved At'])
    def safe_cell(value):
        text_value = str(value or '')
        return "'" + text_value if text_value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) else text_value
    for ticket in tickets:
        student_name = 'Anonymous' if ticket.is_anonymous else (
            f'{ticket.student.first_name} {ticket.student.last_name}' if ticket.student else 'Account deleted'
        )
        writer.writerow([
            safe_cell(ticket.ticket_id),
            safe_cell(student_name),
            safe_cell('Hidden' if ticket.is_anonymous else (ticket.student.email if ticket.student else '')),
            safe_cell(ticket.category),
            ticket.rating,
            safe_cell(ticket.subject),
            safe_cell(ticket.details),
            ticket.application_id or '',
            safe_cell(ticket.application.job.title if ticket.application else ''),
            safe_cell(ticket.status),
            safe_cell(f'{ticket.assignee.first_name} {ticket.assignee.last_name}' if ticket.assignee else ''),
            ticket.created_at.isoformat() if ticket.created_at else '',
            ticket.resolved_at.isoformat() if ticket.resolved_at else '',
        ])
    output.seek(0)
    return send_file(BytesIO(output.getvalue().encode('utf-8-sig')), mimetype='text/csv',
                     as_attachment=True, download_name='student-feedback.csv')


@main.route('/staff/feedback/settings/anonymous', methods=['POST'])
@role_required('admin')
def update_feedback_settings():
    settings = _feedback_settings()
    settings.anonymous_enabled = request.form.get('anonymous_enabled') == 'on'
    db.session.commit()
    flash(f"Anonymous feedback is now {'enabled' if settings.anonymous_enabled else 'disabled'}.", 'success')
    return redirect(url_for('main.staff_feedback'))


@main.route('/student/application/<int:application_id>')
@role_required('student')
def student_application_detail(application_id):
    application = get_model_or_404(Application, application_id)
    if application.user_id != g.user.id:
        abort(403)
    application_data = mongo_safe_find_one({'application_id': str(application_id)})
    interviews = Interview.query.filter_by(application_id=application.id).order_by(Interview.scheduled_at.asc()).all()
    interview_access = _interview_access_value(application)
    interview_status = 'Not Started'
    if interview_access == 'granted':
        interview_status = 'Granted'
    elif interview_access == 'completed':
        interview_status = 'Completed'
    return render_template('student_application_detail.html', application=application, application_data=application_data, interviews=interviews, status_history=_status_history(application), interview_access=interview_access, interview_status=interview_status)


@main.route('/student/application/<int:application_id>/withdraw', methods=['POST'])
@role_required('student')
def student_withdraw_application(application_id):
    application = get_model_or_404(Application, application_id)
    if application.user_id != g.user.id:
        abort(403)
    if application.status not in {'Rejected', 'Offered', 'Withdrawn'}:
        _set_application_status(application, 'Withdrawn')
        db.session.commit()
        flash('Application withdrawn.', 'success')
    return redirect(url_for('main.student_applications'))


def _recruiter_application_or_404(application_id):
    application = get_model_or_404(Application, application_id)
    if application.job.user_id != g.user.id:
        abort(403)
    return application


def _comparison_record(application):
    filename = application.submitted_resume or application.user.cv_file
    resume_text = ''
    if filename:
        resume_content = read_upload('cv', filename)
        if resume_content is not None:
            try:
                resume_text = extract_resume_text(BytesIO(resume_content), filename)
            except (OSError, ValueError):
                logging.warning('Could not read resume for application %s', application.id)
    feedback_data = mongo_safe_find_one({'application_id': str(application.id)}) or {}
    feedback_scores = [float(item.get('score', 0) or 0) for item in feedback_data.get('feedback', [])]
    score = application.ai_score or (sum(feedback_scores) / len(feedback_scores) / 10 if feedback_scores else 0)
    return {
        'application_id': application.id,
        'name': f'{application.user.first_name} {application.user.last_name}',
        'email': application.user.email,
        'applied_at': application.timestamp,
        'resume_filename': filename,
        'score': score,
        'feedback': feedback_data.get('feedback', []),
        'responses': feedback_data.get('responses', {}),
        'resume_text': resume_text,
        'interviews': application.interviews,
    }


@main.route('/recruiter/applications')
@role_required('recruiter')
def recruiter_applications(forced_job_id=None):
    jobs = Job.query.filter_by(user_id=g.user.id).order_by(Job.title.asc()).all()
    query = Application.query.join(Job).join(User, Application.user_id == User.id).filter(Job.user_id == g.user.id)
    job_id = forced_job_id or request.args.get('job_id', type=int)
    status = request.args.get('status', '').strip()
    search = request.args.get('search', '').strip()
    search = request.args.get('search', '').strip()
    min_score = request.args.get('min_score', type=float)
    date_from = request.args.get('date_from', '').strip()
    date_to = request.args.get('date_to', '').strip()
    sort = request.args.get('sort', 'date')
    if job_id:
        query = query.filter(Application.job_id == job_id)
    if status in APPLICATION_STATUSES or status in {'Pending', 'Accepted'}:
        query = query.filter(Application.status == status)
    if search:
        term = f'%{search}%'
        query = query.filter(db.or_(User.first_name.ilike(term), User.last_name.ilike(term), User.email.ilike(term)))
    if min_score is not None:
        query = query.filter(db.or_(
            db.and_(Application.ai_score <= 1, Application.ai_score >= min_score / 100),
            db.and_(Application.ai_score > 1, Application.ai_score >= min_score)
        ))
    try:
        if date_from:
            query = query.filter(Application.timestamp >= datetime.strptime(date_from, '%Y-%m-%d'))
        if date_to:
            query = query.filter(Application.timestamp < datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1))
    except ValueError:
        flash('Use valid application dates.', 'warning')
    if sort == 'score':
        query = query.order_by(Application.ai_score.desc(), Application.timestamp.desc())
    elif sort == 'status':
        query = query.order_by(Application.status.asc(), Application.timestamp.desc())
    else:
        sort = 'date'
        query = query.order_by(Application.timestamp.desc())
    pagination = query.paginate(
        page=request.args.get('page', 1, type=int),
        per_page=20,
        error_out=False,
    )
    applications = pagination.items
    breakdown = {item: sum(1 for application in applications if ('Offered' if application.status == 'Accepted' else ('Under Review' if application.status == 'Pending' else application.status)) == item) for item in ('Applied', 'Under Review', 'Interview', 'Shortlisted', 'Next Round', 'Offered', 'Rejected')}
    return render_template('recruiter_applications.html', applications=applications, pagination=pagination, jobs=jobs, selected_job=job_id, selected_status=status, selected_sort=sort, breakdown=breakdown)


@main.route('/recruiter/applications/<int:job_id>')
@role_required('recruiter')
def recruiter_applications_job(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)
    return recruiter_applications(forced_job_id=job.id)


@main.route('/recruiter/applications/candidate/<int:application_id>')
@role_required('recruiter')
def recruiter_application_profile(application_id):
    application = _recruiter_application_or_404(application_id)
    record = _comparison_record(application)
    comparison = rank_resume_comparison([record], application.job.description)['candidates'][0]
    application_data = mongo_safe_find_one({'application_id': str(application.id)}) or {}
    ai_interview = next((item for item in application.interviews if item.question_set_id and item.responses), None)
    if ai_interview:
        application_data = dict(application_data)
        application_data['responses'] = json.loads(ai_interview.responses or '{}')
        scores = json.loads(ai_interview.ai_scores or '{}')
        application_data['feedback'] = [{'feedback': f'AI interview score: {scores.get(key, 0)}/10'} for key in application_data['responses']]
    return render_template('recruiter_candidate_profile.html', application=application, candidate=comparison, application_data=application_data, interviews=application.interviews, status_history=_status_history(application))


@main.route('/recruiter/application/<int:application_id>/grant-interview-access', methods=['POST'])
@role_required('recruiter')
def grant_interview_access(application_id):
    application = _recruiter_application_or_404(application_id)
    action = request.form.get('action', 'grant')
    if action == 'reset':
        application.interview_access = 'pending'
        if application.status == 'Interview':
            _set_application_status(application, 'Under Review')
        flash('Interview access reset for this candidate.', 'warning')
    else:
        application.interview_access = 'granted'
        if application.status in {'Applied', 'Under Review'}:
            _set_application_status(application, 'Interview')
        flash('Interview access granted. The candidate can now start the AI interview.', 'success')
    db.session.commit()
    return redirect(url_for('main.recruiter_application_profile', application_id=application.id))


@main.route('/recruiter/applications/<int:application_id>/update', methods=['POST'])
@role_required('recruiter')
def update_recruiter_application(application_id):
    application = _recruiter_application_or_404(application_id)
    status = request.form.get('status', '').strip()
    if status in APPLICATION_STATUSES:
        _set_application_status(application, status)
    application.recruiter_notes = request.form.get('recruiter_notes', '').strip()
    application.recruiter_notes_visible = request.form.get('recruiter_notes_visible') == 'on'
    db.session.commit()
    flash('Application profile updated.', 'success')
    return redirect(url_for('main.recruiter_application_profile', application_id=application.id))


@main.route('/student/application/<int:application_id>/resume')
@role_required('student')
def student_application_resume(application_id):
    application = get_model_or_404(Application, application_id)
    if application.user_id != g.user.id or not application.submitted_resume:
        abort(404)
    resume = read_upload('cv', application.submitted_resume)
    if resume is None:
        abort(404)
    mimetype = mimetypes.guess_type(application.submitted_resume)[0] or 'application/octet-stream'
    return uploaded_bytes_response(resume, application.submitted_resume, mimetype)


@main.route('/recruiter/screening/application/<int:application_id>/resume')
@role_required('recruiter')
def recruiter_application_resume(application_id):
    application = get_model_or_404(Application, application_id)
    if application.job.user_id != g.user.id:
        abort(403)
    filename = application.submitted_resume or application.user.cv_file
    resume = read_upload('cv', filename) if filename else None
    if resume is None:
        abort(404)
    mimetype = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    return uploaded_bytes_response(resume, filename, mimetype)

@main.route('/student/interview/<int:application_id>', methods=['GET', 'POST'])
@role_required('student')
def student_interview(application_id):
    application = get_model_or_404(Application, application_id)
    if application.user_id != g.user.id:
        abort(403)

    if _interview_access_value(application) == 'pending':
        flash('Interview access not yet granted by the recruiter.', 'warning')
        return redirect(url_for('main.student_application_detail', application_id=application.id))

    requested_interview_id = request.args.get('interview_id', type=int)
    if request.method == 'POST':
        requested_interview_id = request.form.get('interview_id', type=int) or requested_interview_id
    interview_query = (Interview.query.filter(Interview.application_id == application.id)
                      .filter(Interview.interview_type.in_({'AI Interview', 'AI'}))
                      .filter(Interview.question_set_id.isnot(None)))
    interview = (
        interview_query.filter_by(id=requested_interview_id).first_or_404()
        if requested_interview_id
        else interview_query.order_by(Interview.created_at.desc()).first()
    )

    if interview is None:
        if not current_app.config.get('API_TOKEN'):
            flash(
                'AI interview generation is not configured. Contact the recruiter '
                'to arrange a manual interview.',
                'warning',
            )
            return redirect(url_for('main.student_application_detail', application_id=application.id))
        resume_text = ''
        resume_content = read_upload('cv', application.submitted_resume) if application.submitted_resume else None
        if resume_content is not None:
            try:
                resume_text = extract_resume_text(BytesIO(resume_content), application.submitted_resume)
            except Exception as exc:
                logging.warning('Could not read resume for AI interview generation: %s', exc)
        job_description = application.job.description
        generated_questions = generate_interview_questions(resume_text or application.user.bio or application.user.skills or '', job_description, max_retries=2)
        cleaned_questions = []
        for item in generated_questions:
            if isinstance(item, str):
                q = item.strip().strip('-*• ')
                if q and q.endswith('?'):
                    cleaned_questions.append(q)
        if len(cleaned_questions) < 5:
            flash(
                'AI interview question generation is unavailable. Contact the recruiter '
                'to arrange a manual interview.',
                'warning',
            )
            return redirect(url_for('main.student_application_detail', application_id=application.id))
        question_set = InterviewQuestionSet(job_id=application.job_id, questions=json.dumps(cleaned_questions[:8]), is_active=False)
        db.session.add(question_set)
        db.session.commit()
        interview = Interview(
            application_id=application.id,
            interviewer_id=application.job.user_id,
            interview_type='AI Interview',
            interview_round='Technical',
            scheduled_at=datetime.utcnow(),
            duration_minutes=30,
            question_set_id=question_set.id,
            status='In Progress',
            started_at=datetime.utcnow(),
            access_granted_at=datetime.utcnow(),
            questions=json.dumps(cleaned_questions[:8]),
            config=json.dumps({'difficulty': 'Medium', 'interview_type': 'Technical', 'criteria': ''}),
        )
        db.session.add(interview)
        db.session.commit()

    if _interview_access_value(application) == 'completed':
        try:
            evaluation_report = json.loads(interview.evaluation_report or '{}')
        except (TypeError, ValueError):
            evaluation_report = {}
        return render_template('student_interview.html', application=application, interview=interview, questions=_interview_questions(interview), locked=True, responses=json.loads(interview.responses or '{}'), completed=True, remaining_seconds=0, evaluation_report=evaluation_report)

    if interview.status in {'Invited', 'Scheduled', 'Rescheduled'} and interview.started_at is None:
        interview.status = 'In Progress'
        interview.started_at = datetime.utcnow()
        db.session.commit()

    if request.method == 'POST':
        questions = _interview_questions(interview)
        try:
            current_index = int(request.form.get('question_index', -1))
        except (TypeError, ValueError):
            abort(400)
        responses = json.loads(interview.responses or '{}') if interview.responses else {}
        expected_index = len(responses)
        if current_index < 0 or current_index >= len(questions) or current_index != expected_index:
            abort(400, description='Interview answers must be submitted in order.')
        submitted_answer = request.form.get('answer', '').strip()

        time_expired = bool(
            interview.started_at
            and datetime.utcnow() >= interview.started_at + timedelta(minutes=interview.duration_minutes)
        )
        if not submitted_answer and not time_expired:
            flash('Please provide a response before continuing.', 'warning')
            return render_template('student_interview.html', application=application, interview=interview, questions=questions, locked=False, responses=responses, current_index=current_index, can_submit=False, remaining_seconds=interview.duration_minutes * 60)

        responses[str(current_index)] = submitted_answer
        interview.responses = json.dumps(responses)
        interview.status = 'In Progress'
        interview.started_at = interview.started_at or datetime.utcnow()
        db.session.commit()

        is_last_question = current_index + 1 >= len(questions) or time_expired
        if is_last_question and not time_expired and interview.follow_up_count < 2:
            try:
                interview_config = json.loads(interview.config or '{}')
            except (TypeError, ValueError):
                interview_config = {}
            followup_context = (
                f"{application.job.title}\n{application.job.description}\n"
                f"Required skills: {interview_config.get('skills', '')}\n"
                f"Qualifications: {interview_config.get('qualifications', '')}"
            )
            followup = generate_interview_followup(
                questions[current_index], submitted_answer, followup_context
            )
            if followup and followup not in questions:
                questions.append(followup)
                interview.questions = json.dumps(questions)
                interview.follow_up_count += 1
                db.session.commit()
        if current_index + 1 < len(questions):
            return redirect(url_for('main.student_interview', application_id=application.id, interview_id=interview.id))

        try:
            config = json.loads(interview.config or '{}')
        except (TypeError, ValueError):
            config = {}
        evaluation_context = '\n'.join((
            application.job.title,
            application.job.description,
            f"Required skills: {config.get('skills', '')}",
            f"Qualifications: {config.get('qualifications', '')}",
        ))
        resume_text = ''
        if application.submitted_resume:
            resume_content = read_upload('cv', application.submitted_resume)
            if resume_content is not None:
                try:
                    resume_text = extract_resume_text(BytesIO(resume_content), application.submitted_resume)
                except (OSError, ValueError) as error:
                    logging.warning(
                        'Could not read resume for application %s during interview scoring: %s',
                        application.id,
                        error,
                    )
        scores = {}
        evaluation_data = {}
        for idx, question in enumerate(questions):
            answer = responses.get(str(idx), '').strip()
            if not answer:
                continue
            result = evaluate_interview_response(question, answer, evaluation_context, resume_text)
            scores[str(idx)] = result['score']
            evaluation_data[str(idx)] = {'question': question, 'answer': answer, 'score': result['score'], 'feedback': result['feedback']}

        transcript = [
            {'question': questions[idx], 'answer': responses.get(str(idx), '')}
            for idx in range(len(questions)) if responses.get(str(idx), '').strip()
        ]
        report = evaluate_interview_transcript(
            json.dumps(transcript, ensure_ascii=False), evaluation_context,
            config.get('criteria', ''),
        )
        numeric_scores = [
            score for score in scores.values()
            if isinstance(score, (int, float))
        ]
        overall_score = (
            round(sum(numeric_scores) / len(numeric_scores), 1)
            if numeric_scores else None
        )
        if report is None:
            average = round((sum(numeric_scores) / len(numeric_scores)) * 10) if numeric_scores else None
            recommendation = (
                'Strongly Recommended' if average is not None and average >= 80
                else 'Recommended' if average is not None and average >= 65
                else 'Not Recommended' if average is not None
                else 'Manual Review Required'
            )
            report = {
                'overall_score': average,
                'technical_knowledge': average,
                'communication': average,
                'problem_solving': average,
                'confidence': average,
                'job_compatibility': average,
                'strengths': [],
                'weaknesses': (
                    ['AI evaluation service was unavailable; manual review is recommended.']
                    if numeric_scores else []
                ),
                'summary': (
                    'Provisional score based on per-answer AI evaluations; detailed AI evaluation was unavailable.'
                    if numeric_scores else
                    'No automated score was generated. A recruiter must review the interview manually.'
                ),
                'recommendation': recommendation,
                'source': 'provisional' if numeric_scores else 'unavailable',
            }
        interview.evaluation_report = json.dumps(report)
        interview.recommendation = report['recommendation']
        interview.ai_scores = json.dumps(scores)
        interview.responses = json.dumps(responses)
        interview.overall_score = overall_score
        interview.status = 'Completed'
        interview.completed_at = datetime.utcnow()
        interview.updated_at = datetime.utcnow()
        application.interview_access = 'completed'
        _set_application_status(application, 'Under Review')
        db.session.commit()
        mongo_safe_insert({
            'application_id': str(application.id),
            'user_id': str(g.user.id),
            'job_id': str(application.job_id),
            'interview_status': 'completed',
            'responses': responses,
            'scores': scores,
            'ai_feedback': evaluation_data,
            'overall_score': overall_score,
            'evaluation_report': report,
        })
        if report['source'] == 'unavailable':
            flash(
                'Interview saved. AI evaluation is unavailable; a recruiter must review it manually.',
                'warning',
            )
        else:
            flash('AI interview completed successfully. Your recruiter can now review the score and transcript.', 'success')
        return redirect(url_for('main.student_interview', application_id=application.id, interview_id=interview.id))

    questions = _interview_questions(interview)
    responses = json.loads(interview.responses or '{}') if interview.responses else {}
    current_index = len(responses)
    if current_index >= len(questions):
        current_index = max(0, len(questions) - 1)
    remaining_seconds = interview.duration_minutes * 60
    if interview.started_at:
        remaining_seconds = max(
            0, interview.duration_minutes * 60 - int((datetime.utcnow() - interview.started_at).total_seconds())
        )
    if interview.status == 'Completed':
        try:
            evaluation_report = json.loads(interview.evaluation_report or '{}')
        except (TypeError, ValueError):
            evaluation_report = {}
        return render_template('student_interview.html', application=application, interview=interview, questions=questions, locked=True, responses=responses, current_index=0, completed=True, evaluation_report=evaluation_report)
    if remaining_seconds == 0 and interview.started_at:
        flash('The interview time limit has elapsed. Submit the current answer to complete the interview.', 'warning')
    return render_template('student_interview.html', application=application, interview=interview, questions=questions, locked=False, responses=responses, current_index=current_index, can_submit=False, remaining_seconds=remaining_seconds)

@main.route('/student/profile', methods=['GET', 'POST'])
@role_required('student')
def student_profile():
    if request.method == 'POST':
        experience_value = request.form.get('experience_years', '').strip()
        try:
            experience_years = float(experience_value) if experience_value else None
        except ValueError:
            flash('Enter a valid number of years of experience.', 'danger')
            return redirect(url_for('main.student_profile'))
        if experience_years is not None and not 0 <= experience_years <= 60:
            flash('Experience must be between 0 and 60 years.', 'danger')
            return redirect(url_for('main.student_profile'))
        location = request.form.get('location', g.user.location or '').strip()
        if len(location) > 100:
            flash('Location must be 100 characters or fewer.', 'danger')
            return redirect(url_for('main.student_profile'))
        g.user.first_name = request.form.get('first_name', g.user.first_name)
        g.user.last_name = request.form.get('last_name', g.user.last_name)
        g.user.bio = request.form.get('bio', g.user.bio)
        g.user.location = location or None
        g.user.skills = request.form.get('skills', g.user.skills)
        g.user.education = request.form.get('education', g.user.education)
        g.user.experience_years = experience_years
        resume = request.files.get('resume')
        profile_photo = request.files.get('profile_photo')
        if resume and resume.filename:
            allowed = {'.pdf', '.txt', '.doc', '.docx'}
            ext = os.path.splitext(resume.filename)[1].lower()
            if ext not in allowed:
                flash('Resume must be PDF, DOC, DOCX, or TXT.', 'danger')
                return redirect(url_for('main.student_profile'))
            filename = secure_filename(resume.filename)
            saved_name = f"profile_{g.user.id}_{uuid.uuid4().hex}_{filename}"
            save_upload('cv', saved_name, resume)
            g.user.cv_file = saved_name
        if profile_photo and profile_photo.filename:
            ext = os.path.splitext(profile_photo.filename)[1].lower()
            if ext not in {'.png', '.jpg', '.jpeg', '.webp'}:
                flash('Profile photo must be PNG, JPG, JPEG, or WEBP.', 'danger')
                return redirect(url_for('main.student_profile'))
            photo_name = secure_filename(f'profile_{g.user.id}_{uuid.uuid4().hex}{ext}')
            save_upload('photos', photo_name, profile_photo)
            g.user.profile_photo = photo_name
        db.session.commit()
        flash('Profile updated successfully.', 'success')
        return redirect(url_for('main.student_profile'))

    return render_template('student_profile.html', user=g.user)

@main.route('/create_job', methods=['GET', 'POST'])
@role_required('recruiter')
def create_job():
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        location = request.form.get('location', '').strip()
        experience = request.form.get('experience', '').strip()
        description = request.form.get('description', '').strip()
        salary = request.form.get('salary', '').strip()
        job_type = request.form.get('job_type', 'Full-time').strip()
        job_role = request.form.get('job_role', 'General').strip()
        manager_id = request.form.get('hiring_manager_id', type=int)
        required_skills = request.form.get('required_skills', '').strip()
        minimum_qualification = request.form.get('minimum_qualification', '').strip()
        number_of_openings = request.form.get('number_of_openings', 1, type=int) or 1
        deadline_value = request.form.get('application_deadline', '').strip()
        application_deadline = None
        if deadline_value:
            try:
                application_deadline = datetime.strptime(deadline_value, '%Y-%m-%d')
            except ValueError:
                flash('Enter a valid application deadline.', 'danger')
                return redirect(url_for('main.create_job'))
        hiring_manager = _resolve_hiring_manager(g.user, manager_id)
        if manager_id and hiring_manager is None:
            flash('Choose an active hiring manager from the available list.', 'warning')
            return redirect(url_for('main.create_job'))
        if not _valid_job_posting(title, location, experience, description, salary, job_role):
            flash('Please provide a genuine job title, role, location, description, and valid salary.', 'danger')
            return redirect(url_for('main.create_job'))

        new_job = Job(
            title=title,
            location=location,
            experience=experience,
            description=description,
            salary=salary,
            job_type=job_type or 'Full-time',
            job_role=job_role or 'General',
            user_id=g.user.id,
            hiring_manager_id=hiring_manager.id if hiring_manager else None,
            required_skills=required_skills or None,
            minimum_qualification=minimum_qualification or None,
            number_of_openings=max(1, min(number_of_openings, 100)),
            application_deadline=application_deadline,
        )
        db.session.add(new_job)
        db.session.commit()
        flash('Job created successfully!', 'success')
        return redirect(url_for('main.my_jobs'))

    hiring_managers = _organization_hiring_managers(g.user)
    return render_template('create_job.html', hiring_managers=hiring_managers)

@main.route('/my_jobs')
@role_required('recruiter')
def my_jobs():
    jobs = Job.query.filter_by(user_id=g.user.id).all()
    return render_template('my_jobs.html', jobs=jobs)

@main.route('/edit_job/<int:job_id>', methods=['GET', 'POST'])
@role_required('recruiter')
def edit_job(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        location = request.form.get('location', '').strip()
        experience = request.form.get('experience', '').strip()
        description = request.form.get('description', '').strip()
        salary = request.form.get('salary', '').strip()
        job_role = request.form.get('job_role', job.job_role or 'General').strip()
        required_skills = request.form.get('required_skills', '').strip()
        minimum_qualification = request.form.get('minimum_qualification', '').strip()
        number_of_openings = request.form.get('number_of_openings', 1, type=int) or 1
        manager_id = request.form.get('hiring_manager_id', type=int)
        hiring_manager = _resolve_hiring_manager(g.user, manager_id)
        if manager_id and hiring_manager is None:
            flash('Choose an active hiring manager from the available list.', 'warning')
            return redirect(url_for('main.edit_job', job_id=job.id))
        if not _valid_job_posting(title, location, experience, description, salary, job_role):
            flash('Please provide a genuine job title, role, location, description, and valid salary.', 'danger')
            return redirect(url_for('main.edit_job', job_id=job.id))
        job.title, job.location, job.experience = title, location, experience
        job.description, job.salary, job.job_role = description, salary, job_role
        job.job_type = request.form.get('job_type', job.job_type or 'Full-time').strip() or 'Full-time'
        job.required_skills = required_skills or None
        job.minimum_qualification = minimum_qualification or None
        job.number_of_openings = max(1, min(number_of_openings, 100))
        job.hiring_manager_id = hiring_manager.id if hiring_manager else None
        db.session.commit()
        flash('Job updated successfully!', 'success')
        return redirect(url_for('main.my_jobs'))

    hiring_managers = _organization_hiring_managers(g.user)
    return render_template('edit_job.html', job=job, hiring_managers=hiring_managers)

@main.route('/delete_job/<int:job_id>', methods=['POST'])
@role_required('recruiter')
def delete_job(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)

    applications = Application.query.filter_by(job_id=job.id).all()
    for application in applications:
        Interview.query.filter_by(application_id=application.id).delete(synchronize_session=False)
        db.session.delete(application)
    InterviewQuestionSet.query.filter_by(job_id=job.id).delete(synchronize_session=False)
    db.session.delete(job)
    db.session.commit()
    flash('Job deleted successfully!', 'success')
    return redirect(url_for('main.my_jobs'))

@main.route('/settings', methods=['GET', 'POST'])
def settings():
    if 'user_id' not in session:
        flash('You need to sign in first.', 'danger')
        return redirect(url_for('main.auth'))

    user = db.session.get(User, session['user_id'])
    
    if user is None:
        flash('User not found.', 'danger')
        return redirect(url_for('main.auth'))

    if request.method == 'POST':
        if 'change_password' in request.form:
            current_password = request.form.get('current_password', '')
            new_password = request.form.get('new_password', '')
            confirm_password = request.form.get('confirm_password', '')
            password_matches = check_password_hash(user.password, current_password) if user.password.startswith(('scrypt:', 'pbkdf2:')) else user.password == current_password
            if not password_matches:
                flash('The current password is incorrect.', 'danger')
            elif not _password_is_strong(new_password):
                flash('New password must be 12+ characters and include uppercase, lowercase, number, and symbol.', 'danger')
            elif new_password != confirm_password:
                flash('New passwords do not match.', 'danger')
            else:
                user.password = generate_password_hash(new_password)
                db.session.commit()
                flash('Password changed successfully.', 'success')
            return redirect(url_for('main.settings'))
        # Handle General Settings Form Submission
        if 'save_changes' in request.form:
            # Fetching and validating form data
            first_name = request.form.get('first_name')
            last_name = request.form.get('last_name')
            company_name = request.form.get('company_name')
            email = request.form.get('email')
            phone_number = request.form.get('phone_number')
            birthday = request.form.get('birthday')

            # Ensure no required fields are empty
            if not all([first_name, last_name, company_name, email, phone_number, birthday]):
                flash('All fields are required.', 'danger')
                return redirect(url_for('main.settings'))

            # Update user details
            user.first_name = first_name
            user.last_name = last_name
            user.company_name = company_name
            user.email = email
            user.phone_number = phone_number
            user.birthday = birthday

            # Handle Profile Photo Upload
            if 'profile_photo' in request.files:
                profile_photo = request.files['profile_photo']
                if profile_photo and allowed_file(profile_photo.filename, {'jpg', 'jpeg', 'png'}):
                    extension = os.path.splitext(profile_photo.filename)[1].lower()
                    photo_filename = secure_filename(f'profile_{user.id}_{uuid.uuid4().hex}{extension}')
                    save_upload('photos', photo_filename, profile_photo)
                    user.profile_photo = photo_filename

            # Commit changes to the database
            try:
                db.session.commit()
                flash('General settings updated successfully!', 'success')
            except Exception as e:
                db.session.rollback()
                logging.error(f"Error updating settings: {e}")
                flash('An error occurred while updating your settings. Please try again.', 'danger')

            return redirect(url_for('main.settings'))

        # Handle CV Upload Form Submission
        if 'upload_cv' in request.form:
            if 'cv_file' in request.files:
                cv_file = request.files['cv_file']
                if cv_file and allowed_file(cv_file.filename, {'pdf'}):
                    extension = os.path.splitext(cv_file.filename)[1].lower()
                    cv_filename = secure_filename(f'cv_{user.id}_{uuid.uuid4().hex}{extension}')
                    save_upload('cv', cv_filename, cv_file)
                    user.cv_file = cv_filename

            # Commit changes to the database
            try:
                db.session.commit()
                flash('CV uploaded successfully!', 'success')
            except Exception as e:
                db.session.rollback()
                logging.error(f"Error uploading CV: {e}")
                flash('An error occurred while uploading your CV. Please try again.', 'danger')

            return redirect(url_for('main.settings'))

    return render_template('settings.html', user=user)

@main.route('/job/<int:job_id>')
def job_detail(job_id):
    if g.user is None:
        flash('You need to sign in first.', 'danger')
        return redirect(url_for('main.auth'))

    job = get_model_or_404(Job, job_id)
    job.description = markdown(job.description)
    return render_template('job_detail.html', job=job)


def _submit_application_without_ai_interview(job, resume_filename, similarity_score):
    application = Application(
        user_id=g.user.id,
        job_id=job.id,
        submitted_resume=resume_filename,
        ai_score=float(similarity_score),
        message=str(similarity_score),
        status='Applied',
        status_history=json.dumps([{
            'status': 'Applied',
            'timestamp': datetime.utcnow().isoformat(),
        }]),
    )
    db.session.add(application)
    db.session.commit()
    return application


@main.route('/apply/<int:job_id>', methods=['GET'])
@role_required('student')
def apply(job_id):
    job = get_model_or_404(Job, job_id)
    if not job.is_open:
        flash('This job is no longer accepting applications.', 'warning')
        return redirect(url_for('main.job_detail', job_id=job.id))

    existing_application_sqlite = Application.query.filter_by(user_id=g.user.id, job_id=job_id).first()
    existing_application_mongo = mongo_safe_find_one({
        'user_id': str(g.user.id),
        'job_id': str(job_id)
    })

    if existing_application_sqlite or existing_application_mongo:
        flash('You have already applied for this job.', 'alert')
        return redirect(url_for('main.job_detail', job_id=job_id))

    if not g.user.cv_file:
        flash('Please upload your CV in settings before applying.', 'danger')
        return redirect(url_for('main.settings'))

    cv_content = read_upload('cv', g.user.cv_file)
    if cv_content is None:
        flash('CV file not found. Please upload again.', 'danger')
        return redirect(url_for('main.settings'))

    try:
        with pdfplumber.open(BytesIO(cv_content)) as pdf:
            text = ''.join(page.extract_text() for page in pdf.pages if page.extract_text())
    except Exception as e:
        logging.error(f"Failed to process CV: {e}")
        flash('Failed to process CV.', 'danger')
        return redirect(url_for('main.job_detail', job_id=job_id))

    match, similarity_score = evaluate_cv(text, job.description)
    if not match:
        flash(f'Your CV does not meet the current match threshold. Resume match score: {similarity_score:.2f}', 'warning')
        return redirect(url_for('main.job_detail', job_id=job_id))

    if not current_app.config.get('API_TOKEN'):
        _submit_application_without_ai_interview(job, g.user.cv_file, similarity_score)
        flash(
            'Application submitted. AI interview generation is not configured; '
            'the recruiter can review your application manually.',
            'warning',
        )
        return redirect(url_for('main.student_applications'))

    questions = generate_interview_questions(text, job.description)
    if len([item for item in questions if isinstance(item, str) and item.strip().endswith('?')]) < 5:
        _submit_application_without_ai_interview(job, g.user.cv_file, similarity_score)
        flash(
            'Application submitted. AI interview generation is unavailable; '
            'the recruiter can review your application manually.',
            'warning',
        )
        return redirect(url_for('main.student_applications'))
    session['questions'] = questions
    session['current_question'] = 0
    session['responses'] = {}
    session['job_id'] = job_id
    session['similarity_score'] = similarity_score

    return redirect(url_for('main.interview_questions'))

@main.route('/interview_questions', methods=['GET', 'POST'])
@role_required('student')
def interview_questions():
    questions = session.get('questions')
    current_question = session.get('current_question', 0)
    responses = session.get('responses', {})

    if request.method == 'POST':
        response = request.form.get('response')
        if response:
            responses[str(current_question)] = response
            session['responses'] = responses
            current_question += 1
            session['current_question'] = current_question

            if current_question >= len(questions):
                return redirect(url_for('main.review_responses'))

    if current_question < len(questions):
        question = questions[current_question]
        return render_template('interview_questions.html', question_number=current_question + 1, question_text=question)
    else:
        return redirect(url_for('main.review_responses'))

@main.route('/review_responses')
@role_required('student')
def review_responses():
    return render_template('loading.html', next_url = url_for('main.generate_feedbacks'))

@main.route('/generate_feedbacks')
@role_required('student')
def generate_feedbacks():
    responses = session.get('responses', {})
    questions = session.get('questions', [])
    job_id = session.get('job_id')
    job = get_model_or_404(Job, job_id)
    if not job.is_open:
        flash('This job is no longer accepting applications.', 'warning')
        return redirect(url_for('main.student_jobs'))
    if Application.query.filter_by(user_id=g.user.id, job_id=job.id).first():
        flash('You have already applied for this job.', 'info')
        return redirect(url_for('main.view_applications'))
    similarity_score = session.get('similarity_score')

    feedback_list = []
    for idx, response in responses.items():
        question = questions[int(idx)]
        feedback = generate_feedback(question, response, job.description)
        score = extract_score(feedback)
        time.sleep(2)  
        feedback_list.append({
            'question': question,
            'response': response,
            'feedback': feedback,
            'score':score
        })

    new_application = Application(
        user_id=g.user.id,
        job_id=job_id,
        message=str(similarity_score or ''),
        timestamp=datetime.utcnow(),
        status='Applied',
        status_history=json.dumps([{'status': 'Applied', 'timestamp': datetime.utcnow().isoformat()}]),
    )
    db.session.add(new_application)
    db.session.commit()

    application_data = {
        'application_id': str(new_application.id),
        'user_id': str(g.user.id),
        'job_id': str(job_id),
        'responses': convert_keys_to_strings(responses),
        'feedback': feedback_list
    }
    mongo_safe_insert(application_data)

    flash('Application submitted successfully!', 'success')
    return redirect(url_for('main.view_applications'))

@main.route('/view_applications')
@role_required('student')
def view_applications():
    applications = (Application.query
                    .join(Job, Application.job_id == Job.id)
                    .filter(Application.user_id == g.user.id)
                    .order_by(Application.timestamp.desc())
                    .all())
    status_aliases = {'Pending': 'Under Review', 'Accepted': 'Offered'}
    applications_list = [{
        'id': application.id,
        'job_title': application.job.title,
        'application_date': application.timestamp.strftime('%b %d, %Y') if application.timestamp else 'N/A',
        'status': status_aliases.get(application.status, application.status)
    } for application in applications]

    return render_template('view_applications.html', applications=applications_list)

@main.route('/view_candidates/<int:job_id>')
@role_required('recruiter')
def view_candidates(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)

    applications = Application.query.filter_by(job_id=job_id).all()
    candidates = []
    for app in applications:
        user = db.session.get(User, app.user_id)
        candidates.append({
            'application_id': app.id,
            'name': f"{user.first_name} {user.last_name}",
            'email': user.email,
            'phone': user.phone_number,
            'status': app.status,
            'applied_on': app.timestamp
        })

    return render_template('view_candidates.html', candidates=candidates, job=job)

@main.route('/view_interview/<int:application_id>')
@role_required('recruiter')
def view_interview(application_id):
    application = get_model_or_404(Application, application_id)
    job = db.session.get(Job, application.job_id)
    if job.user_id != g.user.id:
        abort(403)

    application_data = mongo_safe_find_one({'application_id': str(application_id)})
    if not application_data:
        flash('Interview data not found.', 'danger')
        return redirect(url_for('main.view_candidates', job_id=job.id))

    feedback_list = application_data.get('feedback', [])
    
    # Pass application_id to the template
    return render_template('view_interview.html', feedback_list=feedback_list, applicant=application.user, application_id=application_id)

@main.route('/accept_application/<int:application_id>', methods=['POST'])
@role_required('recruiter')
def accept_application(application_id):
    application = get_model_or_404(Application, application_id)
    job = db.session.get(Job, application.job_id)
    if job.user_id != g.user.id:
        abort(403)

    _set_application_status(application, 'Offered')
    db.session.commit()
    flash('Application accepted.', 'success')
    return redirect(url_for('main.view_candidates', job_id=job.id))

@main.route('/reject_application/<int:application_id>', methods=['POST'])
@role_required('recruiter')
def reject_application(application_id):
    application = get_model_or_404(Application, application_id)
    job = db.session.get(Job, application.job_id)
    if job.user_id != g.user.id:
        abort(403)

    _set_application_status(application, 'Rejected')
    db.session.commit()
    flash('Application rejected.', 'success')
    return redirect(url_for('main.view_candidates', job_id=job.id))

@main.route('/dashboard')
@role_required('recruiter')
def dashboard():
    jobs = Job.query.filter_by(user_id=g.user.id).order_by(Job.date_posted.desc()).all()
    application_query = Application.query.join(Job).filter(Job.user_id == g.user.id)
    interview_query = Interview.query.join(Application).join(Job).filter(Job.user_id == g.user.id)
    recruiter_stats = {
        'total_jobs': len(jobs),
        'active_jobs': Job.query.filter_by(user_id=g.user.id, is_open=True).count(),
        'applications': application_query.count(),
        'shortlisted': application_query.filter(
            Application.status.in_({'Shortlisted', 'Next Round'})
        ).count(),
        'interviews': interview_query.filter(
            Interview.status.in_({'Invited', 'Scheduled', 'Rescheduled', 'In Progress'})
        ).count(),
        'hired': application_query.filter(Application.status == 'Accepted').count(),
        'rejected': application_query.filter(Application.status == 'Rejected').count(),
    }
    recent_applications = (application_query
                           .options(joinedload(Application.user), joinedload(Application.job))
                           .order_by(Application.timestamp.desc()).limit(6).all())
    upcoming_interviews = (interview_query
                           .filter(Interview.status.in_({'Invited', 'Scheduled', 'Rescheduled'}))
                           .options(
                               joinedload(Interview.application).joinedload(Application.user),
                               joinedload(Interview.application).joinedload(Application.job),
                           )
                           .order_by(Interview.scheduled_at.desc()).limit(5).all())
    return render_template('dashboard.html', jobs=jobs, recruiter_stats=recruiter_stats,
                           recent_applications=recent_applications, upcoming_interviews=upcoming_interviews)

@main.route('/hiring-manager/dashboard')
@role_required('hiring_manager')
def hiring_manager_dashboard():
    jobs = (Job.query.filter_by(hiring_manager_id=g.user.id)
            .options(joinedload(Job.recruiter))
            .order_by(Job.title.asc()).all())
    job_ids = {job.id for job in jobs}
    job_filter_raw = request.args.get('job_id', '').strip()
    if job_filter_raw and not job_filter_raw.isdigit():
        abort(400, description='Choose a valid assigned job.')
    job_id = int(job_filter_raw) if job_filter_raw else None
    if job_id is not None and job_id not in job_ids:
        abort(404)

    start_raw = request.args.get('date_from', '').strip()
    end_raw = request.args.get('date_to', '').strip()
    try:
        date_from = date.fromisoformat(start_raw) if start_raw else None
        date_to = date.fromisoformat(end_raw) if end_raw else None
    except ValueError:
        abort(400, description='Use valid dates for the analytics range.')
    if date_from and date_to and date_from > date_to:
        abort(400, description='The start date must be on or before the end date.')

    application_query = (
        Application.query.join(Job).join(Application.user)
        .filter(Job.hiring_manager_id == g.user.id)
        .options(
            joinedload(Application.user),
            joinedload(Application.job).joinedload(Job.recruiter),
            selectinload(Application.hiring_manager_decisions).joinedload(HiringManagerDecision.manager),
        )
    )
    if job_id is not None:
        application_query = application_query.filter(Application.job_id == job_id)

    candidate_search = request.args.get('candidate', '').strip()[:100]
    skill_filter = request.args.get('skill', '').strip()[:80]
    status_filter = request.args.get('status', '').strip()
    experience_filter = request.args.get('experience', '').strip()
    if candidate_search:
        search_pattern = f'%{candidate_search}%'
        application_query = application_query.filter(or_(
            User.first_name.ilike(search_pattern),
            User.last_name.ilike(search_pattern),
            (User.first_name + ' ' + User.last_name).ilike(search_pattern),
        ))
    if skill_filter:
        application_query = application_query.filter(User.skills.ilike(f'%{skill_filter}%'))
    if status_filter:
        if status_filter not in APPLICATION_STATUSES:
            abort(400, description='Choose a valid application status.')
        application_query = application_query.filter(Application.status == status_filter)
    if experience_filter == 'fresher':
        application_query = application_query.filter(
            or_(User.experience_years.is_(None), User.experience_years < 1)
        )
    elif experience_filter == '1-3':
        application_query = application_query.filter(
            User.experience_years >= 1, User.experience_years < 3
        )
    elif experience_filter == '3plus':
        application_query = application_query.filter(User.experience_years >= 3)
    elif experience_filter:
        abort(400, description='Choose a valid experience range.')

    sort = request.args.get('sort', 'newest')
    if sort == 'score_desc':
        application_query = application_query.order_by(Application.ai_score.desc(), Application.timestamp.desc())
    elif sort == 'score_asc':
        application_query = application_query.order_by(Application.ai_score.asc(), Application.timestamp.desc())
    elif sort == 'oldest':
        application_query = application_query.order_by(Application.timestamp.asc())
    elif sort == 'newest':
        application_query = application_query.order_by(Application.timestamp.desc())
    else:
        abort(400, description='Choose a valid candidate sort order.')

    try:
        page = max(1, int(request.args.get('page', '1')))
        per_page = int(request.args.get('per_page', '20'))
    except (TypeError, ValueError):
        abort(400, description='Use a valid page and page size.')
    if per_page not in {10, 20, 50}:
        abort(400, description='Page size must be 10, 20, or 50.')
    pagination = application_query.paginate(page=page, per_page=per_page, error_out=False)

    assigned_applications = Application.query.join(Job).filter(
        Job.hiring_manager_id == g.user.id
    )
    total_candidates = assigned_applications.with_entities(Application.user_id).distinct().count()
    metrics = {
        'assigned_jobs': len(jobs),
        'candidates': total_candidates,
        'pending_reviews': assigned_applications.filter(
            Application.status.in_({'Applied', 'Under Review', 'On Hold'})
        ).count(),
        'shortlisted': assigned_applications.filter(
            Application.status.in_({'Shortlisted', 'Next Round'})
        ).count(),
        'awaiting_decision': assigned_applications.filter(
            Application.status.in_({'Interview Completed', 'Selected'})
        ).count(),
        'selected': assigned_applications.filter(
            Application.status.in_({'Selected', 'Offered'})
        ).count(),
    }

    interviews_query = (
        Interview.query.join(Application).join(Job)
        .filter(Job.hiring_manager_id == g.user.id)
    )
    metrics['interviews_scheduled'] = interviews_query.filter(
        Interview.status.in_({'Invited', 'Scheduled', 'Rescheduled', 'In Progress'})
    ).count()
    metrics['interviews_completed'] = interviews_query.filter(Interview.status == 'Completed').count()
    interviews = (interviews_query.options(
        joinedload(Interview.application).joinedload(Application.user),
        joinedload(Interview.application).joinedload(Application.job).joinedload(Job.recruiter),
        selectinload(Interview.hiring_manager_reviews),
    ).order_by(Interview.scheduled_at.asc()).limit(12).all())
    review_map = {
        interview.id: next(
            (review for review in interview.hiring_manager_reviews if review.manager_id == g.user.id),
            None,
        )
        for interview in interviews
    }

    application_counts = dict(
        db.session.query(Application.job_id, func.count(Application.id))
        .join(Job)
        .filter(Job.hiring_manager_id == g.user.id)
        .group_by(Application.job_id)
        .all()
    )
    tasks = (HiringManagerTask.query.filter_by(manager_id=g.user.id, status='Open')
             .options(
                 joinedload(HiringManagerTask.job),
                 joinedload(HiringManagerTask.application).joinedload(Application.user),
             )
             .order_by(HiringManagerTask.due_at.asc().nullslast(), HiringManagerTask.created_at.desc())
             .limit(20).all())
    messages = (HiringManagerMessage.query.join(Job)
                .filter(
                    Job.hiring_manager_id == g.user.id,
                    or_(
                        HiringManagerMessage.sender_id == g.user.id,
                        HiringManagerMessage.recipient_id == g.user.id,
                    ),
                )
                .options(
                    joinedload(HiringManagerMessage.job),
                    joinedload(HiringManagerMessage.application).joinedload(Application.user),
                    joinedload(HiringManagerMessage.sender),
                    joinedload(HiringManagerMessage.recipient),
                )
                .order_by(HiringManagerMessage.created_at.desc()).limit(20).all())
    notifications = (DemoNotification.query.filter_by(user_id=g.user.id)
                     .order_by(DemoNotification.created_at.desc()).limit(10).all())
    activities = (DemoActivity.query.filter_by(actor_user_id=g.user.id)
                  .order_by(DemoActivity.created_at.desc()).limit(8).all())

    analytics_query = Application.query.join(Job).filter(Job.hiring_manager_id == g.user.id)
    if job_id is not None:
        analytics_query = analytics_query.filter(Application.job_id == job_id)
    if date_from:
        analytics_query = analytics_query.filter(
            Application.timestamp >= datetime.combine(date_from, datetime.min.time())
        )
    if date_to:
        analytics_query = analytics_query.filter(
            Application.timestamp < datetime.combine(date_to + timedelta(days=1), datetime.min.time())
        )
    analytics_rows = analytics_query.with_entities(
        Application.status, Application.status_history
    ).all()
    status_counts = {}
    stage_durations = []
    for application_status, raw_history in analytics_rows:
        status_counts[application_status] = status_counts.get(application_status, 0) + 1
        try:
            history = json.loads(raw_history or '[]')
        except (TypeError, ValueError):
            history = []
        if not isinstance(history, list):
            continue
        parsed_times = []
        for entry in history:
            if not isinstance(entry, dict):
                continue
            try:
                parsed_times.append(datetime.fromisoformat(entry['timestamp']))
            except (KeyError, TypeError, ValueError):
                continue
        stage_durations.extend(
            max(0, (current - previous).total_seconds() / 86400)
            for previous, current in zip(parsed_times, parsed_times[1:])
        )
    total_analytics_applications = len(analytics_rows)
    reviewed_count = sum(count for status, count in status_counts.items() if status != 'Applied')
    shortlisted_count = status_counts.get('Shortlisted', 0) + status_counts.get('Next Round', 0)
    selected_count = status_counts.get('Selected', 0) + status_counts.get('Offered', 0)
    analytics = {
        'applications': total_analytics_applications,
        'review_completion': round(reviewed_count / total_analytics_applications * 100) if total_analytics_applications else 0,
        'shortlisting_rate': round(shortlisted_count / total_analytics_applications * 100) if total_analytics_applications else 0,
        'selection_rate': round(selected_count / total_analytics_applications * 100) if total_analytics_applications else 0,
        'average_stage_days': round(sum(stage_durations) / len(stage_durations), 1) if stage_durations else None,
        'status_counts': sorted(status_counts.items(), key=lambda item: item[0]),
    }
    analytics_interviews = (Interview.query.join(Application).join(Job)
                            .filter(Job.hiring_manager_id == g.user.id))
    if job_id is not None:
        analytics_interviews = analytics_interviews.filter(Application.job_id == job_id)
    if date_from:
        analytics_interviews = analytics_interviews.filter(
            Interview.scheduled_at >= datetime.combine(date_from, datetime.min.time())
        )
    if date_to:
        analytics_interviews = analytics_interviews.filter(
            Interview.scheduled_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time())
        )
    interview_statuses = [status for (status,) in analytics_interviews.with_entities(Interview.status).all()]
    completed_interviews = sum(status == 'Completed' for status in interview_statuses)
    analytics['interview_completion'] = (
        round(completed_interviews / len(interview_statuses) * 100) if interview_statuses else 0
    )
    analytics['pending_decisions'] = metrics['awaiting_decision']
    analytics['jobs_over_time'] = {}
    analytics_jobs = [job for job in jobs if job_id is None or job.id == job_id]
    for job in analytics_jobs:
        if date_from and job.date_posted.date() < date_from:
            continue
        if date_to and job.date_posted.date() > date_to:
            continue
        month = job.date_posted.strftime('%Y-%m')
        analytics['jobs_over_time'][month] = analytics['jobs_over_time'].get(month, 0) + 1
    analytics['jobs_over_time'] = sorted(analytics['jobs_over_time'].items())

    pending_evaluations = interviews_query.filter(Interview.status == 'Completed').outerjoin(
        HiringManagerInterviewReview,
        and_(
            HiringManagerInterviewReview.interview_id == Interview.id,
            HiringManagerInterviewReview.manager_id == g.user.id,
        ),
    ).filter(HiringManagerInterviewReview.id.is_(None)).count()
    pending_messages = HiringManagerMessage.query.join(Job).filter(
        Job.hiring_manager_id == g.user.id,
        HiringManagerMessage.sender_id == g.user.id,
        HiringManagerMessage.status == 'Pending',
    ).count()
    deadline_reminders = Job.query.filter(
        Job.hiring_manager_id == g.user.id,
        Job.is_open.is_(True),
        Job.application_deadline.isnot(None),
        Job.application_deadline >= datetime.utcnow(),
        Job.application_deadline <= datetime.utcnow() + timedelta(days=7),
    ).count()
    alerts = [
        {'title': 'New applications', 'count': assigned_applications.filter(
            Application.timestamp >= datetime.utcnow() - timedelta(days=7)
        ).count(), 'anchor': '#candidates'},
        {'title': 'Candidates awaiting review', 'count': metrics['pending_reviews'], 'anchor': '#candidates'},
        {'title': 'Upcoming interviews', 'count': interviews_query.filter(
            Interview.status.in_({'Scheduled', 'Rescheduled', 'Invited'}),
            Interview.scheduled_at >= datetime.utcnow(),
        ).count(), 'anchor': '#interviews'},
        {'title': 'Pending interview evaluations', 'count': pending_evaluations, 'anchor': '#interviews'},
        {'title': 'Recruiter messages awaiting response', 'count': pending_messages, 'anchor': '#collaboration'},
        {'title': 'Job deadlines within 7 days', 'count': deadline_reminders, 'anchor': '#jobs'},
        {'title': 'Unread notifications', 'count': DemoNotification.query.filter_by(
            user_id=g.user.id, is_read=False
        ).count(), 'anchor': '#notifications'},
    ]
    return render_template(
        'hiring_manager_dashboard.html',
        jobs=jobs,
        application_counts=application_counts,
        applications=pagination.items,
        pagination=pagination,
        interviews=interviews,
        review_map=review_map,
        metrics=metrics,
        analytics=analytics,
        tasks=tasks,
        messages=messages,
        notifications=notifications,
        activities=activities,
        alerts=alerts,
        pending_evaluations=pending_evaluations,
        pending_messages=pending_messages,
        candidate_search=candidate_search,
        skill_filter=skill_filter,
        status_filter=status_filter,
        experience_filter=experience_filter,
        selected_job_id=job_id,
        selected_sort=sort,
        selected_per_page=per_page,
        date_from=start_raw,
        date_to=end_raw,
        statuses=sorted(APPLICATION_STATUSES),
    )


def _hiring_manager_job_or_403(job_id):
    job = get_model_or_404(Job, job_id)
    if job.hiring_manager_id != g.user.id:
        abort(403)
    return job


def _hiring_manager_application_or_403(application_id):
    application = get_model_or_404(Application, application_id)
    if application.job.hiring_manager_id != g.user.id:
        abort(403)
    return application


def _manager_skill_list(value):
    if isinstance(value, list):
        values = value
    else:
        raw = str(value or '').strip()
        try:
            parsed = json.loads(raw)
            values = parsed if isinstance(parsed, list) else re.split(r'[,;\n]+', raw)
        except (TypeError, ValueError):
            values = re.split(r'[,;\n]+', raw)
    return [str(item).strip() for item in values if str(item).strip()]


def _manager_recruitment_skill_match(candidate_skills, job_skills):
    candidate_values = _manager_skill_list(candidate_skills)
    required_values = _manager_skill_list(job_skills)
    normalized = {skill.casefold() for skill in candidate_values}
    matching = [skill for skill in required_values if skill.casefold() in normalized]
    missing = [skill for skill in required_values if skill.casefold() not in normalized]
    return matching, missing


def _manager_experience_match(experience_years, requirement):
    if experience_years is None:
        return 'Candidate experience is not provided.'
    ranges = re.findall(
        r'(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)',
        str(requirement or ''),
        flags=re.IGNORECASE,
    )
    if ranges:
        minimum, maximum = map(float, ranges[0])
        if minimum <= experience_years <= maximum:
            return f'{experience_years:g} reported years fall within the listed {minimum:g}–{maximum:g} year range.'
        return f'{experience_years:g} reported years are outside the listed {minimum:g}–{maximum:g} year range; verify context.'
    return (
        f'{experience_years:g} reported years; the job uses a qualitative "{requirement}" level, '
        'so verify fit against the role criteria.'
    )


def _manager_education_match(education, qualification):
    if not education or not qualification:
        return 'Candidate education or job qualification is not provided.'
    options = [
        item.strip().casefold()
        for item in re.split(r'[,/]|\bor\b', qualification, flags=re.IGNORECASE)
        if item.strip()
    ]
    if any(option in education.casefold() for option in options):
        return 'Candidate education contains a listed qualification.'
    return 'No listed qualification was found in the candidate profile; review equivalent credentials manually.'


def _record_hiring_manager_decision(application, action, reason, interview=None, legacy_action=None):
    if action not in HIRING_MANAGER_DECISION_STATUSES:
        abort(400, description='Choose a valid hiring recommendation.')
    if action == 'reject' and not reason:
        abort(400, description='A reason is required before rejecting a candidate.')
    target_status = HIRING_MANAGER_DECISION_STATUSES[action] or application.status
    latest = (HiringManagerDecision.query.filter_by(
        application_id=application.id,
        manager_id=g.user.id,
    ).order_by(HiringManagerDecision.created_at.desc()).first())
    if latest and latest.action == action and latest.reason == (reason or None) and latest.new_status == target_status:
        return False
    if application.status in {'Rejected', 'Withdrawn', 'Offered'}:
        abort(409, description='This application is in a terminal state and cannot be changed by a hiring manager.')

    previous_status = application.status
    if target_status:
        _set_application_status(application, target_status)
    db.session.add(HiringManagerDecision(
        application=application,
        manager_id=g.user.id,
        action=action,
        previous_status=previous_status,
        new_status=target_status or previous_status,
        reason=reason or None,
        is_demo=bool(g.user.is_demo),
    ))
    db.session.add(DemoActivity(
        actor_user_id=g.user.id,
        action=f"{HIRING_MANAGER_DECISION_LABELS[action]} for {application.job.title}",
        entity_type='application',
        entity_id=application.id,
        is_demo=bool(g.user.is_demo),
    ))
    recipients = {application.job.user_id}
    if HIRING_MANAGER_DECISION_STATUSES[action] is not None:
        recipients.add(application.user_id)
    for recipient_id in recipients:
        recipient = db.session.get(User, recipient_id)
        db.session.add(DemoNotification(
            user_id=recipient_id,
            title=HIRING_MANAGER_DECISION_LABELS[action],
            message=f'{application.user.first_name} {application.user.last_name} — {application.job.title}.',
            notification_type='hiring_decision',
            is_read=False,
            is_demo=bool(recipient.is_demo) if recipient else bool(g.user.is_demo),
        ))
    if interview is not None:
        interview.recommendation = legacy_action or action
        interview.recruiter_feedback = reason or None
    db.session.commit()
    return True


@main.route('/hiring-manager/jobs/<int:job_id>')
@role_required('hiring_manager')
def hiring_manager_job_pipeline(job_id):
    job = _hiring_manager_job_or_403(job_id)
    applications = (Application.query.filter_by(job_id=job.id)
                    .options(
                        joinedload(Application.user),
                        selectinload(Application.hiring_manager_decisions),
                    )
                    .order_by(Application.timestamp.desc()).all())
    interview_counts = dict(
        db.session.query(Interview.application_id, func.count(Interview.id))
        .join(Application)
        .filter(Application.job_id == job.id)
        .group_by(Interview.application_id)
        .all()
    )
    counts = {}
    for application in applications:
        counts[application.status] = counts.get(application.status, 0) + 1
    interviews = (Interview.query.join(Application).filter(Application.job_id == job.id)
                  .options(joinedload(Interview.application).joinedload(Application.user))
                  .order_by(Interview.scheduled_at.desc()).all())
    return render_template(
        'hiring_manager_job.html',
        job=job,
        applications=applications,
        interview_counts=interview_counts,
        counts=counts,
        interviews=interviews,
    )


@main.route('/hiring-manager/applications/<int:application_id>')
@role_required('hiring_manager')
def hiring_manager_application_review(application_id):
    application = (Application.query.options(
        joinedload(Application.user),
        joinedload(Application.job).joinedload(Job.recruiter),
        selectinload(Application.hiring_manager_decisions).joinedload(HiringManagerDecision.manager),
        selectinload(Application.interviews).selectinload(Interview.hiring_manager_reviews),
    ).filter(Application.id == application_id).first())
    if application is None:
        abort(404)
    if application.job.hiring_manager_id != g.user.id:
        abort(403)
    matching_skills, missing_skills = _manager_recruitment_skill_match(
        application.user.skills, application.job.required_skills
    )
    if application.matching_skills:
        matching_skills = _manager_skill_list(application.matching_skills)
    if application.missing_skills:
        missing_skills = _manager_skill_list(application.missing_skills)
    decisions = application.hiring_manager_decisions
    reviews = [review for interview in application.interviews
               for review in interview.hiring_manager_reviews
               if review.manager_id == g.user.id]
    messages = (HiringManagerMessage.query.filter_by(application_id=application.id)
                .options(
                    joinedload(HiringManagerMessage.sender),
                    joinedload(HiringManagerMessage.response_author),
                )
                .order_by(HiringManagerMessage.created_at.desc()).all())
    return render_template(
        'hiring_manager_candidate.html',
        application=application,
        matching_skills=matching_skills,
        missing_skills=missing_skills,
        decisions=decisions,
        reviews=reviews,
        messages=messages,
        skill_values=_manager_skill_list(application.user.skills),
        experience_match=_manager_experience_match(
            application.user.experience_years, application.job.experience
        ),
        education_match=_manager_education_match(
            application.user.education, application.job.minimum_qualification
        ),
        score_percent=round(
            min(100, max(0, (application.ai_score or 0) * (100 if (application.ai_score or 0) <= 1 else 1)))
        ),
    )


@main.route('/hiring-manager/applications/<int:application_id>/decision', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_application_decision(application_id):
    application = _hiring_manager_application_or_403(application_id)
    action = request.form.get('action', '').strip()
    if action not in HIRING_MANAGER_DECISION_STATUSES:
        abort(400, description='Choose a valid hiring recommendation.')
    reason = request.form.get('reason', '').strip()
    if len(reason) > 2000:
        abort(400, description='Decision notes must be 2,000 characters or fewer.')
    if action == 'reject' and not reason:
        abort(400, description='A reason is required before rejecting a candidate.')
    if not _record_hiring_manager_decision(application, action, reason):
        flash('This recommendation has already been recorded.', 'info')
        return redirect(url_for('main.hiring_manager_dashboard', _anchor='decisions'))
    flash('Hiring recommendation saved and the recruiter was notified. AI scores remain advisory.', 'success')
    return redirect(url_for('main.hiring_manager_dashboard', _anchor='decisions'))


@main.route('/hiring-manager/applications/<int:application_id>/messages', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_application_message(application_id):
    application = _hiring_manager_application_or_403(application_id)
    body = request.form.get('body', '').strip()
    message_type = request.form.get('message_type', 'comment').strip()
    if not body or len(body) > 4000:
        abort(400, description='Enter a message of up to 4,000 characters.')
    if message_type not in {'comment', 'request_information', 'interview_feedback', 'suitability'}:
        abort(400, description='Choose a valid collaboration message type.')
    recruiter = application.job.recruiter
    message = HiringManagerMessage(
        job_id=application.job_id,
        application_id=application.id,
        sender_id=g.user.id,
        recipient_id=recruiter.id,
        body=body,
        message_type=message_type,
        is_demo=bool(g.user.is_demo),
    )
    db.session.add(message)
    db.session.add(DemoNotification(
        user_id=recruiter.id,
        title='Hiring manager message',
        message=f'{g.user.first_name} {g.user.last_name} sent a message about {application.job.title}.',
        notification_type='manager_message',
        is_demo=bool(recruiter.is_demo),
    ))
    db.session.commit()
    flash('Message sent to the assigned recruiter.', 'success')
    return redirect(url_for('main.hiring_manager_application_review', application_id=application.id))


@main.route('/hiring-manager/interviews/<int:interview_id>/feedback', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_interview_feedback(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if interview.application.job.hiring_manager_id != g.user.id:
        abort(403)
    if interview.status != 'Completed':
        abort(400, description='Interview feedback can only be submitted after the interview is completed.')
    rating_fields = ('technical_knowledge', 'problem_solving', 'communication', 'role_suitability')
    try:
        ratings = {field: int(request.form.get(field, '')) for field in rating_fields}
    except (TypeError, ValueError):
        abort(400, description='Provide a 1–5 rating for every evaluation category.')
    if any(value < 1 or value > 5 for value in ratings.values()):
        abort(400, description='Evaluation ratings must be between 1 and 5.')
    recommendation = request.form.get('recommendation', '').strip()
    allowed_recommendations = {'Recommend', 'Next Round', 'Request another interview', 'Hold', 'Do not recommend'}
    if recommendation not in allowed_recommendations:
        abort(400, description='Choose a valid interview recommendation.')
    comments = request.form.get('comments', '').strip()
    if not comments or len(comments) > 4000:
        abort(400, description='Enter interview feedback of up to 4,000 characters.')
    review = HiringManagerInterviewReview.query.filter_by(
        interview_id=interview.id,
        manager_id=g.user.id,
    ).first()
    if review is None:
        review = HiringManagerInterviewReview(
            interview_id=interview.id,
            manager_id=g.user.id,
            is_demo=bool(g.user.is_demo),
        )
        db.session.add(review)
    for field, rating in ratings.items():
        setattr(review, field, rating)
    review.recommendation = recommendation
    review.comments = comments
    db.session.commit()
    flash('Interview evaluation saved.', 'success')
    return redirect(url_for('main.hiring_manager_dashboard', _anchor='interviews'))


@main.route('/hiring-manager/applications/<int:application_id>/interviews', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_schedule_interview(application_id):
    application = _hiring_manager_application_or_403(application_id)
    if application.status in {'Rejected', 'Withdrawn', 'Offered'}:
        abort(409, description='This application cannot be scheduled for another interview.')
    interview_type = request.form.get('interview_type', 'Live Interview').strip()
    question_set = None
    if interview_type == 'AI Interview':
        question_set = (InterviewQuestionSet.query.filter_by(
            job_id=application.job_id,
            is_active=True,
        ).order_by(InterviewQuestionSet.created_at.desc()).first())
        if question_set is None:
            flash('A finalized interview question set is required before scheduling an AI interview.', 'warning')
            return redirect(url_for('main.hiring_manager_application_review', application_id=application.id))
    if interview_type not in {'AI Interview', 'Live Interview'}:
        abort(400, description='Choose AI Interview or Live Interview.')
    interview_round = request.form.get('interview_round', 'Screening').strip()
    if interview_round not in {'Screening', 'Technical', 'Behavioral', 'Final', 'Coding', 'HR'}:
        abort(400, description='Choose a valid interview round.')
    payload = request.form.to_dict()
    payload['interviewer_names'] = payload.get('interviewer_names', '').strip() or (
        f'{g.user.first_name} {g.user.last_name}' if interview_type == 'Live Interview' else ''
    )
    try:
        interview = _create_scheduled_interview(application, application.job, payload, question_set)
    except ValueError as error:
        flash(str(error), 'warning')
        return redirect(url_for('main.hiring_manager_application_review', application_id=application.id))

    question_text = request.form.get('questions', '').strip()
    if question_text and interview_type == 'Live Interview':
        interview.questions = json.dumps([
            line.strip() for line in question_text.splitlines() if line.strip()
        ][:20])
    interview.interview_round = interview_round
    _set_application_status(application, 'Interview Scheduled')
    recruiter = application.job.recruiter
    for recipient in (application.user, recruiter):
        db.session.add(DemoNotification(
            user_id=recipient.id,
            title='Interview scheduled',
            message=f'{application.job.title} interview scheduled for {interview.scheduled_at:%b %d, %Y at %H:%M} UTC.',
            notification_type='interview_schedule',
            is_demo=bool(recipient.is_demo),
        ))
    db.session.commit()
    _notify_interview(
        interview,
        f'Interview scheduled: {application.job.title}',
        f'Your {interview.interview_type} for {application.job.title} is scheduled for '
        f'{interview.scheduled_at:%B %d, %Y at %H:%M} UTC for {interview.duration_minutes} minutes.'
        + (f' Meeting link: {interview.meeting_link}' if interview.meeting_link else ''),
    )
    flash('Interview scheduled and candidate/recruiter notifications were created.', 'success')
    return redirect(url_for('main.hiring_manager_application_review', application_id=application.id))


@main.route('/hiring-manager/compare')
@role_required('hiring_manager')
def hiring_manager_compare():
    raw_ids = request.args.getlist('application_ids')
    if not 2 <= len(raw_ids) <= 4 or any(not item.isdigit() for item in raw_ids):
        abort(400, description='Select two to four candidates to compare.')
    application_ids = list(dict.fromkeys(int(item) for item in raw_ids))
    if not 2 <= len(application_ids) <= 4:
        abort(400, description='Select two to four different candidates to compare.')
    applications = (Application.query.filter(Application.id.in_(application_ids))
                    .options(
                        joinedload(Application.user),
                        joinedload(Application.job).joinedload(Job.recruiter),
                        selectinload(Application.interviews).selectinload(Interview.hiring_manager_reviews),
                    ).all())
    if len(applications) != len(application_ids):
        abort(404)
    if any(application.job.hiring_manager_id != g.user.id for application in applications):
        abort(403)
    if len({application.job_id for application in applications}) != 1:
        abort(400, description='Candidates can only be compared for the same job.')
    for application in applications:
        application.manager_matching, application.manager_missing = _manager_recruitment_skill_match(
            application.user.skills, application.job.required_skills
        )
        completed_interviews = [
            item for item in application.interviews
            if item.status == 'Completed'
        ]
        application.manager_interview_score = (
            round(sum(item.overall_score or 0 for item in completed_interviews) / len(completed_interviews), 1)
            if completed_interviews else None
        )
        application.manager_review = next((
            review for interview in application.interviews
            for review in interview.hiring_manager_reviews
            if review.manager_id == g.user.id
        ), None)
    return render_template('hiring_manager_compare.html', applications=applications)


@main.route('/hiring-manager/tasks', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_create_task():
    title = request.form.get('title', '').strip()
    if not title or len(title) > 160:
        abort(400, description='Enter a task title of up to 160 characters.')
    priority = request.form.get('priority', 'Normal').strip()
    if priority not in {'Low', 'Normal', 'High'}:
        abort(400, description='Choose Low, Normal, or High priority.')
    job_raw = request.form.get('job_id', '').strip()
    application_raw = request.form.get('application_id', '').strip()
    job = _hiring_manager_job_or_403(int(job_raw)) if job_raw.isdigit() else None
    if job_raw and job is None:
        abort(400, description='Choose a valid assigned job.')
    application = None
    if application_raw:
        if not application_raw.isdigit():
            abort(400, description='Choose a valid candidate application.')
        application = _hiring_manager_application_or_403(int(application_raw))
        if job and application.job_id != job.id:
            abort(400, description='The selected candidate does not belong to this job.')
        job = application.job
    if job_raw and not job_raw.isdigit():
        abort(400, description='Choose a valid assigned job.')
    due_raw = request.form.get('due_at', '').strip()
    try:
        due_at = datetime.strptime(due_raw, '%Y-%m-%d') if due_raw else None
    except ValueError:
        abort(400, description='Choose a valid task due date.')
    db.session.add(HiringManagerTask(
        manager_id=g.user.id,
        job_id=job.id if job else None,
        application_id=application.id if application else None,
        title=title,
        priority=priority,
        due_at=due_at,
        is_demo=bool(g.user.is_demo),
    ))
    db.session.commit()
    flash('Task added to your hiring workspace.', 'success')
    return redirect(url_for('main.hiring_manager_dashboard', _anchor='tasks'))


@main.route('/hiring-manager/tasks/<int:task_id>/complete', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_complete_task(task_id):
    task = get_model_or_404(HiringManagerTask, task_id)
    if task.manager_id != g.user.id:
        abort(403)
    if task.status != 'Completed':
        task.status = 'Completed'
        task.completed_at = datetime.utcnow()
        db.session.commit()
    return redirect(url_for('main.hiring_manager_dashboard', _anchor='tasks'))


@main.route('/hiring-manager/notifications/read', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_mark_notifications_read():
    DemoNotification.query.filter_by(user_id=g.user.id, is_read=False).update(
        {'is_read': True}, synchronize_session=False
    )
    db.session.commit()
    flash('Notifications marked as read.', 'success')
    return redirect(url_for('main.hiring_manager_dashboard', _anchor='notifications'))


@main.route('/hiring-manager/reports/applications.csv')
@role_required('hiring_manager')
def hiring_manager_applications_csv():
    query = (Application.query.join(Job).join(Application.user)
             .filter(Job.hiring_manager_id == g.user.id)
             .options(joinedload(Application.user), joinedload(Application.job).joinedload(Job.recruiter))
             .order_by(Application.timestamp.desc()))
    job_raw = request.args.get('job_id', '').strip()
    if job_raw:
        if not job_raw.isdigit():
            abort(400, description='Choose a valid assigned job.')
        _hiring_manager_job_or_403(int(job_raw))
        query = query.filter(Application.job_id == int(job_raw))
    start_raw = request.args.get('date_from', '').strip()
    end_raw = request.args.get('date_to', '').strip()
    try:
        date_from = date.fromisoformat(start_raw) if start_raw else None
        date_to = date.fromisoformat(end_raw) if end_raw else None
    except ValueError:
        abort(400, description='Use valid dates for the report range.')
    if date_from and date_to and date_from > date_to:
        abort(400, description='The start date must be on or before the end date.')
    if date_from:
        query = query.filter(Application.timestamp >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(Application.timestamp < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Candidate', 'Job', 'Education', 'Experience years', 'Skills', 'ATS score (advisory)', 'Status', 'Recruiter', 'Applied at'])
    def safe_csv_text(value):
        value = str(value or '')
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value

    for application in query.all():
        score = application.ai_score or 0
        score_percent = score * 100 if score <= 1 else score
        writer.writerow([
            safe_csv_text(f'{application.user.first_name} {application.user.last_name}'),
            safe_csv_text(application.job.title),
            safe_csv_text(application.user.education),
            application.user.experience_years if application.user.experience_years is not None else '',
            safe_csv_text(application.user.skills),
            round(score_percent, 1),
            safe_csv_text(application.status),
            safe_csv_text(f'{application.job.recruiter.first_name} {application.job.recruiter.last_name}'),
            safe_csv_text(application.timestamp.isoformat() if application.timestamp else ''),
        ])
    response = current_app.response_class(output.getvalue(), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename="hiring-manager-applications.csv"'
    return response


@main.route('/recruiter/hiring-manager-messages')
@role_required('recruiter')
def recruiter_hiring_manager_messages():
    messages = (HiringManagerMessage.query.join(Job)
                .filter(Job.user_id == g.user.id)
                .options(
                    joinedload(HiringManagerMessage.job),
                    joinedload(HiringManagerMessage.application).joinedload(Application.user),
                    joinedload(HiringManagerMessage.sender),
                )
                .order_by(HiringManagerMessage.created_at.desc()).all())
    return render_template('recruiter_hiring_manager_messages.html', messages=messages)


@main.route('/recruiter/hiring-manager-messages/<int:message_id>/reply', methods=['POST'])
@role_required('recruiter')
def recruiter_reply_hiring_manager_message(message_id):
    message = get_model_or_404(HiringManagerMessage, message_id)
    if message.recipient_id != g.user.id or message.job.user_id != g.user.id:
        abort(403)
    if message.status != 'Pending':
        abort(409, description='This recruiter request has already been answered.')
    response_body = request.form.get('response_body', '').strip()
    if not response_body or len(response_body) > 4000:
        abort(400, description='Enter a response of up to 4,000 characters.')
    message.response_body = response_body
    message.response_author_id = g.user.id
    message.responded_at = datetime.utcnow()
    message.status = 'Responded'
    db.session.add(DemoNotification(
        user_id=message.sender_id,
        title='Recruiter replied to your message',
        message=f'{g.user.first_name} {g.user.last_name} replied about {message.job.title}.',
        notification_type='manager_message_response',
        is_demo=bool(message.sender.is_demo),
    ))
    db.session.commit()
    flash('Reply sent to the hiring manager.', 'success')
    return redirect(url_for('main.recruiter_hiring_manager_messages'))


@main.route('/hiring-manager/interviews/<int:interview_id>/recommendation', methods=['POST'])
@role_required('hiring_manager')
def hiring_manager_interview_recommendation(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if interview.application.job.hiring_manager_id != g.user.id:
        abort(403)
    if interview.status != 'Completed':
        abort(400, description='Only completed interviews can be reviewed.')
    legacy_action = request.form.get('action', '').strip()
    action_map = {
        'recommend': 'request_recruiter_review',
        'shortlist': 'recommend_shortlist',
        'next_round': 'approve_next_round',
        'reject': 'reject',
    }
    if legacy_action not in action_map:
        abort(400, description='Choose a valid candidate recommendation.')
    feedback = request.form.get('feedback', '').strip()[:2000]
    saved = _record_hiring_manager_decision(
        interview.application,
        action_map[legacy_action],
        feedback,
        interview=interview,
        legacy_action=legacy_action,
    )
    flash(
        'This recommendation has already been recorded.' if not saved
        else 'Hiring manager recommendation saved. Recruiters retain final offer authority.',
        'info' if not saved else 'success',
    )
    return redirect(url_for('main.hiring_manager_dashboard', _anchor='decisions'))


@main.route('/hiring-manager/applications/<int:application_id>/resume')
@role_required('hiring_manager')
def hiring_manager_application_resume(application_id):
    application = get_model_or_404(Application, application_id)
    if application.job.hiring_manager_id != g.user.id:
        abort(403)
    filename = application.submitted_resume or application.user.cv_file
    resume = read_upload('cv', filename) if filename else None
    if resume is None:
        abort(404)
    mimetype = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    return uploaded_bytes_response(resume, filename, mimetype)

@main.route('/recruiter/interviews')
@main.route('/recruiter/ai-screening')
@role_required('recruiter')
def recruiter_interviews():
    return recruiter_interview_schedule()


@main.route('/recruiter/interviews/question-sets')
@role_required('recruiter')
def recruiter_interview_question_sets():
    jobs = [job for job in Job.query.filter_by(user_id=g.user.id).order_by(Job.title.asc()).all() if _is_tech_job(job)]
    return render_template('recruiter_ai_interviews.html', jobs=jobs, selected_job=None, question_set=None, question_set_questions=[], applications=[])


@main.route('/recruiter/interviews/results')
@role_required('recruiter')
def recruiter_interview_results():
    query = (Interview.query.join(Application).join(Job)
                  .filter(Job.user_id == g.user.id, Interview.status == 'Completed',
                          Interview.question_set_id.isnot(None), Interview.interview_type == 'AI Interview'))
    search = request.args.get('search', '').strip()
    job_id = request.args.get('job_id', type=int)
    if job_id:
        query = query.filter(Job.id == job_id)
    if search:
        term = f'%{search}%'
        query = query.join(User, Application.user_id == User.id).filter(
            db.or_(User.first_name.ilike(term), User.last_name.ilike(term), Job.title.ilike(term))
        )
    interviews = (query
                  .order_by(Interview.completed_at.desc(), Interview.updated_at.desc()).all())
    jobs = Job.query.filter_by(user_id=g.user.id).order_by(Job.title.asc()).all()
    reports = {}
    for interview in interviews:
        try:
            reports[interview.id] = json.loads(interview.evaluation_report or '{}')
        except (TypeError, ValueError):
            reports[interview.id] = {}
    return render_template('recruiter_interview_results.html', interviews=interviews, jobs=jobs, search=search, selected_job=job_id, reports=reports)


@main.route('/recruiter/interviews/compare', methods=['POST'])
@role_required('recruiter')
def compare_interview_results():
    interview_ids = {
        int(value) for value in request.form.getlist('interview_ids') if value.isdigit()
    }
    if not 2 <= len(interview_ids) <= 10:
        flash('Select between 2 and 10 completed interviews to compare.', 'warning')
        return redirect(url_for('main.recruiter_interview_results'))
    interviews = (Interview.query.join(Application).join(Job)
                  .filter(Job.user_id == g.user.id, Interview.id.in_(interview_ids),
                          Interview.status == 'Completed', Interview.question_set_id.isnot(None),
                          Interview.interview_type == 'AI Interview')
                  .order_by(Interview.overall_score.desc()).all())
    if len(interviews) != len(interview_ids):
        abort(403)
    reports = {}
    for interview in interviews:
        try:
            reports[interview.id] = json.loads(interview.evaluation_report or '{}')
        except (TypeError, ValueError):
            reports[interview.id] = {}
    return render_template('recruiter_interview_compare.html', interviews=interviews, reports=reports)


@main.route('/recruiter/interviews/<int:interview_id>/report')
@role_required('recruiter', 'hiring_manager', 'admin')
def recruiter_interview_report(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if not _interview_visible_to_user(interview):
        abort(403)
    if interview.status != 'Completed':
        abort(404)
    if interview.question_set_id is None or interview.interview_type not in {'AI Interview', 'AI'}:
        abort(404)
    try:
        report = json.loads(interview.evaluation_report or '{}')
        responses = json.loads(interview.responses or '{}')
    except (TypeError, ValueError):
        report, responses = {}, {}
    questions = _interview_questions(interview)
    config = {}
    try:
        config = json.loads(interview.config or '{}')
    except (TypeError, ValueError):
        logging.warning('Interview %s has invalid stored configuration.', interview.id)
    return render_template(
        'recruiter_interview_report.html', interview=interview, report=report,
        responses=responses, questions=questions, config=config,
        actual_duration_minutes=_interview_actual_duration(interview),
        can_manage=g.user.role == 'recruiter',
    )


@main.route('/recruiter/interviews/<int:interview_id>/decision', methods=['POST'])
@role_required('recruiter')
def update_interview_recommendation(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if not _interview_owner(interview):
        abort(403)
    if interview.status != 'Completed' or interview.question_set_id is None:
        abort(400, description='Only completed AI interview reports can be reviewed.')
    recommendation = request.form.get('recommendation', '').strip()
    allowed_recommendations = {'Strongly Recommended', 'Recommended', 'Not Recommended'}
    if recommendation and recommendation not in allowed_recommendations:
        abort(400, description='Choose a valid recommendation override.')
    action = request.form.get('action', '').strip()
    action_status = {
        'shortlist': ('Shortlisted', 'Selected'),
        'next_round': ('Next Round', 'Next Round'),
        'reject': ('Rejected', 'Rejected'),
    }
    if action and action not in action_status:
        abort(400, description='Choose a valid candidate action.')
    if 'recommendation' in request.form:
        interview.recruiter_recommendation = recommendation or None
    interview.recruiter_feedback = request.form.get('recruiter_feedback', '').strip()[:4000] or None
    if action:
        status, decision = action_status[action]
        _set_application_status(interview.application, status)
        interview.decision = decision
    db.session.commit()
    flash('Interview review saved.', 'success')
    return redirect(url_for('main.recruiter_interview_report', interview_id=interview.id))


@main.route('/recruiter/interviews/<int:interview_id>/report.pdf')
@role_required('recruiter', 'hiring_manager', 'admin')
def download_interview_report(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if not _interview_visible_to_user(interview):
        abort(403)
    if interview.status != 'Completed':
        abort(404)
    if interview.question_set_id is None or interview.interview_type not in {'AI Interview', 'AI'}:
        abort(404)
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        from xml.sax.saxutils import escape
    except ImportError:
        current_app.logger.exception('PDF report dependency is unavailable.')
        abort(503, description='PDF report generation is unavailable. Install the project requirements.')
    try:
        report = json.loads(interview.evaluation_report or '{}')
        responses = json.loads(interview.responses or '{}')
    except (TypeError, ValueError):
        report, responses = {}, {}
    styles = getSampleStyleSheet()
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=letter, rightMargin=0.65 * inch, leftMargin=0.65 * inch)
    story = [
        Paragraph('AI Interview Evaluation Report', styles['Title']),
        Spacer(1, 10),
        Paragraph(
            escape(f"{interview.application.user.first_name} {interview.application.user.last_name} · {interview.application.job.title}"),
            styles['Heading2'],
        ),
        Paragraph(
            escape(f"Interview date: {interview.scheduled_at:%Y-%m-%d %H:%M UTC} · Completed: {(interview.completed_at or interview.updated_at).strftime('%Y-%m-%d %H:%M UTC')} · Duration: {_interview_actual_duration(interview)} minutes"),
            styles['BodyText'],
        ),
        Spacer(1, 12),
    ]
    score_rows = [['Evaluation dimension', 'Score']]
    for label, key in (
        ('Overall', 'overall_score'), ('Technical knowledge', 'technical_knowledge'),
        ('Communication', 'communication'), ('Problem solving', 'problem_solving'),
        ('Confidence evidence', 'confidence'), ('Job compatibility', 'job_compatibility'),
    ):
        score_rows.append([label, f"{report.get(key, 'N/A')}/100" if report.get(key) is not None else 'N/A'])
    score_table = Table(score_rows, colWidths=[4.3 * inch, 1.5 * inch])
    score_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#5746a8')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#dce0e8')),
        ('PADDING', (0, 0), (-1, -1), 7),
    ]))
    story.extend([score_table, Spacer(1, 12), Paragraph('AI Summary', styles['Heading2']),
                  Paragraph(escape(str(report.get('summary', 'No summary available.')), {'\n': '<br/>'}), styles['BodyText']),
                  Spacer(1, 9)])
    for label, key in (('Strengths', 'strengths'), ('Areas to improve', 'weaknesses')):
        story.append(Paragraph(label, styles['Heading3']))
        items = report.get(key, [])
        story.append(Paragraph('<br/>'.join('• ' + escape(str(item)) for item in items) or 'Not provided', styles['BodyText']))
    story.extend([Spacer(1, 10), Paragraph('Interview Transcript', styles['Heading2'])])
    for index, question in enumerate(_interview_questions(interview)):
        answer = responses.get(str(index), '')
        if answer:
            story.extend([
                Paragraph(escape(f'Q{index + 1}: {question}'), styles['Heading4']),
                Paragraph(escape(str(answer), {'\n': '<br/>'}), styles['BodyText']),
                Spacer(1, 7),
            ])
    doc.build(story)
    output.seek(0)
    filename = f"interview-report-{interview.id}.pdf"
    return send_file(output, mimetype='application/pdf', as_attachment=True, download_name=filename)


@main.route('/recruiter/interviews/schedule')
@role_required('recruiter')
def recruiter_interview_schedule():
    jobs = Job.query.filter_by(user_id=g.user.id).order_by(Job.title.asc()).all()
    applicants = Application.query.join(Job).filter(Job.user_id == g.user.id).order_by(Application.timestamp.desc()).all()
    query = Interview.query.join(Application).join(Job).filter(Job.user_id == g.user.id)
    job_id = request.args.get('job_id', type=int)
    interview_type = request.args.get('interview_type', '').strip()
    status = request.args.get('status', '').strip()
    search = request.args.get('search', '').strip()
    date_from = request.args.get('date_from', '').strip()
    date_to = request.args.get('date_to', '').strip()
    if job_id:
        query = query.filter(Job.id == job_id)
    if interview_type in {'AI Interview', 'Live Interview'}:
        query = query.filter(Interview.interview_type == interview_type)
    if status in INTERVIEW_STATUSES | AI_INTERVIEW_STATUSES:
        query = query.filter(Interview.status == status)
    if search:
        term = f'%{search}%'
        query = query.join(User, Application.user_id == User.id).filter(db.or_(User.first_name.ilike(term), User.last_name.ilike(term)))
    try:
        if date_from:
            query = query.filter(Interview.scheduled_at >= datetime.strptime(date_from, '%Y-%m-%d'))
        if date_to:
            query = query.filter(Interview.scheduled_at < datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1))
    except ValueError:
        flash('Use valid schedule dates.', 'warning')
    interviews = query.order_by(Interview.scheduled_at.asc()).all()
    all_interviews = (Interview.query.join(Application).join(Job)
                      .filter(Job.user_id == g.user.id, Interview.question_set_id.isnot(None)).all())
    now = datetime.utcnow()
    week_start = now - timedelta(days=now.weekday())
    week_end = week_start + timedelta(days=7)
    week_items = [item for item in interviews if week_start <= item.scheduled_at < week_end]
    stats = {
        'week': sum(item.status in {'Scheduled', 'Rescheduled'} for item in week_items),
        'month_completed': sum(
            item.status == 'Completed' and item.scheduled_at.year == now.year
            and item.scheduled_at.month == now.month for item in interviews
        ),
        'today': 0,
        'completed': sum(item.status == 'Completed' for item in interviews),
        'cancelled': sum(item.status in {'Cancelled', 'No Show'} for item in interviews),
        'total': len(interviews),
        'ai_total': len(all_interviews),
        'ai_pending': sum(item.status in {'Invited', 'Scheduled', 'Rescheduled'} for item in all_interviews),
        'ai_ongoing': sum(item.status == 'In Progress' for item in all_interviews),
        'ai_completed': sum(item.status == 'Completed' for item in all_interviews),
        'shortlisted': sum(item.application.status == 'Shortlisted' for item in all_interviews),
        'rejected': sum(item.application.status == 'Rejected' for item in all_interviews),
    }
    stats['completion_rate'] = round((stats['ai_completed'] / stats['ai_total']) * 100, 1) if stats['ai_total'] else 0
    stats['pass_rate'] = round((stats['shortlisted'] / stats['ai_completed']) * 100, 1) if stats['ai_completed'] else 0
    stats['fail_rate'] = round((stats['rejected'] / stats['ai_completed']) * 100, 1) if stats['ai_completed'] else 0
    score_distribution = {'Strong (80-100)': 0, 'Good (60-79)': 0, 'Needs review (0-59)': 0}
    job_stats = {}
    for item in all_interviews:
        if item.status == 'Completed':
            score = item.overall_score or 0
            bucket = 'Strong (80-100)' if score >= 8 else 'Good (60-79)' if score >= 6 else 'Needs review (0-59)'
            score_distribution[bucket] += 1
            current = job_stats.setdefault(item.application.job.title, {'completed': 0, 'total': 0, 'score_sum': 0})
            current['completed'] += 1
            current['score_sum'] += score
        job_stats.setdefault(item.application.job.title, {'completed': 0, 'total': 0, 'score_sum': 0})['total'] += 1
    stats['score_distribution'] = score_distribution
    stats['job_stats'] = {
        title: {'completed': values['completed'], 'total': values['total'],
                'average': round(values['score_sum'] / values['completed'], 1) if values['completed'] else 0}
        for title, values in job_stats.items()
    }
    today_items = [item for item in interviews if item.scheduled_at.date() == now.date()]
    stats['today'] = len(today_items)
    stats['cancel_rate'] = round((stats['cancelled'] / len(interviews)) * 100, 1) if interviews else 0
    completed_scores = [item.overall_score for item in interviews if item.status == 'Completed' and item.overall_score is not None]
    stats['avg_score'] = round(sum(completed_scores) / len(completed_scores), 1) if completed_scores else 0
    upcoming_items = [item for item in interviews if item.scheduled_at >= now and item.status in {'Scheduled', 'Rescheduled'}][:5]
    calendar_days = [now.date() + timedelta(days=offset - now.weekday()) for offset in range(14)]
    return render_template('recruiter_interview_schedule.html', jobs=jobs, applicants=applicants, interviews=interviews, today_items=today_items, upcoming_items=upcoming_items, stats=stats, selected_job=job_id, selected_type=interview_type, selected_status=status, calendar_days=calendar_days, today_date=now.date())


def _create_scheduled_interview(application, job, payload, question_set=None):
    interview_type = payload.get('interview_type', 'AI Interview').strip()
    if interview_type not in {'AI Interview', 'Live Interview'}:
        raise ValueError('Choose AI Interview or Live Interview.')
    if interview_type == 'Live Interview' and not payload.get('interviewer_names', '').strip():
        raise ValueError('An interviewer is required for live interviews.')
    try:
        scheduled_at = _scheduled_utc(payload.get('date', ''), payload.get('time', ''), payload.get('timezone_offset', '0'))
        question_config = json.loads(question_set.config or '{}') if question_set else {}
        duration = int(payload.get('duration_minutes', question_config.get('duration_minutes', 30)))
    except (TypeError, ValueError):
        raise ValueError('Choose a valid future date, time, and duration.')
    if scheduled_at <= datetime.utcnow():
        raise ValueError('Interview date and time must be in the future.')
    if duration not in {15, 30, 45, 60}:
        raise ValueError('Duration must be 15, 30, 45, or 60 minutes.')
    duplicate = Interview.query.filter_by(application_id=application.id).filter(Interview.status.in_({'Scheduled', 'Rescheduled', 'In Progress'})).first()
    if duplicate:
        raise ValueError('This candidate already has an active interview for this job.')
    if interview_type == 'AI Interview' and question_set is None:
        raise ValueError('Save a finalized question set for this job first.')
    interview = Interview(application_id=application.id, interviewer_id=g.user.id, scheduled_at=scheduled_at, duration_minutes=duration, interview_type=interview_type, interview_round=question_config.get('interview_type', 'Technical') if interview_type == 'AI Interview' else 'Screening', question_set_id=question_set.id if question_set else None, questions=question_set.questions if question_set and interview_type == 'AI Interview' else None, config=question_set.config if question_set and interview_type == 'AI Interview' else None, meeting_link=payload.get('meeting_link', '').strip() or None, interviewer_names=payload.get('interviewer_names', '').strip() or None, notes=payload.get('notes', '').strip() or None, notes_visible=payload.get('notes_visible') == 'on', scheduled_timezone=payload.get('timezone_name', 'UTC'), status='Scheduled', access_granted_at=datetime.utcnow())
    db.session.add(interview)
    _set_application_status(application, 'Interview')
    application.interview_access = 'granted' if interview_type == 'AI Interview' else application.interview_access
    db.session.commit()
    return interview


@main.route('/recruiter/interviews/schedule/create', methods=['POST'])
@role_required('recruiter')
def create_scheduled_interview():
    application = get_model_or_404(Application, request.form.get('application_id', type=int))
    if application.job.user_id != g.user.id:
        abort(403)
    question_set = None
    if request.form.get('interview_type', 'AI Interview') == 'AI Interview':
        question_set = InterviewQuestionSet.query.filter_by(job_id=application.job_id, is_active=True).order_by(InterviewQuestionSet.created_at.desc()).first()
    try:
        interview = _create_scheduled_interview(application, application.job, request.form, question_set)
    except ValueError as error:
        flash(str(error), 'warning')
    else:
        email_sent = _notify_interview(
            interview, f'Interview scheduled: {application.job.title}',
            f'Your {interview.interview_type} for {application.job.title} is scheduled for '
            f'{interview.scheduled_at:%B %d, %Y at %H:%M} UTC for {interview.duration_minutes} minutes.'
            + (f' Meeting link: {interview.meeting_link}' if interview.meeting_link else '')
        )
        if email_sent:
            flash('Interview scheduled and candidate notified by email.', 'success')
        else:
            flash('Interview scheduled, but email was not sent. Configure SMTP to notify candidates.', 'warning')
    return redirect(url_for('main.recruiter_interview_schedule'))


@main.route('/recruiter/interviews/<int:job_id>')
@role_required('recruiter')
def recruiter_interviews_job(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)
    if not _is_tech_job(job):
        flash('AI Interviews are available for technology roles only.', 'warning')
        return redirect(url_for('main.recruiter_interviews'))
    question_set = InterviewQuestionSet.query.filter_by(job_id=job.id, is_active=True).order_by(InterviewQuestionSet.created_at.desc()).first()
    applications = Application.query.filter_by(job_id=job.id).order_by(Application.timestamp.desc()).all()
    interviews = {item.application_id: item for item in Interview.query.filter(Interview.application_id.in_([item.id for item in applications]), Interview.question_set_id.isnot(None)).all()} if applications else {}
    question_set_questions = _question_list(json.loads(question_set.questions)) if question_set else []
    try:
        question_config = json.loads(question_set.config or '{}') if question_set else {}
    except (TypeError, ValueError):
        question_config = {}
    return render_template('recruiter_ai_interviews.html', jobs=[item for item in Job.query.filter_by(user_id=g.user.id).order_by(Job.title.asc()).all() if _is_tech_job(item)], selected_job=job, question_set=question_set, question_set_questions=question_set_questions, question_config=question_config, applications=applications, interviews=interviews)


@main.route('/recruiter/interviews/<int:job_id>/schedule/<int:application_id>', methods=['POST'])
@role_required('recruiter')
def schedule_ai_interview(job_id, application_id):
    application = _recruiter_application_or_404(application_id)
    if application.job_id != job_id:
        abort(404)
    job = application.job
    question_set = InterviewQuestionSet.query.filter_by(job_id=job_id, is_active=True).order_by(InterviewQuestionSet.created_at.desc()).first()
    if question_set is None:
        flash('Save a finalized question set before scheduling an AI interview.', 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))
    interview_type = request.form.get('interview_type', 'AI Interview')
    if interview_type not in {'AI Interview', 'Live Interview'}:
        abort(400)
    try:
        scheduled_at = _scheduled_utc(request.form.get('date', ''), request.form.get('time', ''), request.form.get('timezone_offset', '0'))
        config = json.loads(question_set.config or '{}')
        duration = int(request.form.get('duration_minutes', config.get('duration_minutes', 30)))
    except (TypeError, ValueError):
        flash('Choose a valid date, time, and duration.', 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))
    if duration not in {15, 30, 45, 60}:
        abort(400)
    interview = (Interview.query.filter_by(application_id=application.id)
                 .filter(Interview.question_set_id.isnot(None))
                 .filter(Interview.status.in_({'Invited', 'Scheduled', 'Rescheduled', 'Cancelled', 'Revoked'}))
                 .order_by(Interview.created_at.desc()).first())
    previous_status = interview.status if interview else None
    if interview is None:
        interview = Interview(application_id=application.id, interviewer_id=g.user.id, scheduled_at=scheduled_at, interview_round='Technical')
    interview.question_set_id = question_set.id
    interview.questions = json.dumps(_question_list(json.loads(question_set.questions)))
    interview.config = json.dumps(config)
    interview.interview_type = interview_type
    interview.scheduled_at = scheduled_at
    interview.duration_minutes = duration
    interview.meeting_link = request.form.get('meeting_link', '').strip() or None
    interview.interviewer_names = request.form.get('interviewer_names', '').strip() or None
    interview.notes = request.form.get('notes', '').strip() or None
    interview.notes_visible = request.form.get('notes_visible') == 'on'
    interview.scheduled_timezone = request.form.get('timezone_name', 'UTC')
    interview.status = 'Rescheduled' if previous_status in {'Scheduled', 'Rescheduled'} else 'Scheduled'
    interview.access_granted_at = interview.access_granted_at or datetime.utcnow()
    application.interview_access = 'granted'
    db.session.add(interview)
    _set_application_status(application, 'Interview')
    db.session.commit()
    email_sent = _notify_interview(interview, f'Interview scheduled: {job.title}', f'Your {interview_type} for {job.title} is scheduled for {scheduled_at:%B %d, %Y at %H:%M} UTC for {duration} minutes.' + (f' Meeting link: {interview.meeting_link}' if interview.meeting_link else ''))
    if not email_sent:
        flash('Interview scheduled, but email was not sent. Configure SMTP to notify candidates.', 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))
    flash('Interview scheduled and candidate notified.', 'success')
    return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))


@main.route('/recruiter/interviews/<int:job_id>/cancel/<int:application_id>', methods=['POST'])
@role_required('recruiter')
def cancel_ai_interview(job_id, application_id):
    application = _recruiter_application_or_404(application_id)
    if application.job_id != job_id:
        abort(404)
    interview = (Interview.query.filter_by(application_id=application.id)
                 .filter(Interview.question_set_id.isnot(None))
                 .order_by(Interview.created_at.desc()).first())
    if interview:
        interview.status = 'Cancelled'
        db.session.commit()
        _notify_interview(interview, f'Interview cancelled: {application.job.title}', f'Your interview for {application.job.title} has been cancelled.')
    return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))


@main.route('/recruiter/interviews/<int:job_id>/start/<int:application_id>', methods=['POST'])
@role_required('recruiter')
def start_ai_interview(job_id, application_id):
    application = _recruiter_application_or_404(application_id)
    if application.job_id != job_id:
        abort(404)
    interview = (Interview.query.filter_by(application_id=application.id)
                 .filter(Interview.question_set_id.isnot(None))
                 .order_by(Interview.created_at.desc()).first())
    if interview is None or interview.status != 'Invited':
        abort(404)
    interview.status = 'In Progress'
    interview.started_at = datetime.utcnow()
    db.session.commit()
    return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))


@main.route('/recruiter/interviews/<int:job_id>/generate', methods=['POST'])
@role_required('recruiter')
def generate_ai_interview_questions(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)
    if not _is_tech_job(job):
        abort(400, description='AI Interviews are available for technology roles only.')
    try:
        config = _ai_interview_config(request.form)
    except ValueError as error:
        flash(str(error), 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))
    questions, ai_generated = _ai_interview_question_set(job, config)
    question_set = InterviewQuestionSet(job_id=job.id, questions=json.dumps(questions), config=json.dumps(config), is_active=True)
    db.session.add(question_set)
    db.session.commit()
    if ai_generated:
        flash('AI questions generated. Review and save this set before inviting candidates.', 'success')
    else:
        flash('AI question generation was unavailable. A starter set was created for you to review; configure API_TOKEN to generate role-specific questions.', 'warning')
    return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))


@main.route('/recruiter/interviews/<int:job_id>/save', methods=['POST'])
@role_required('recruiter')
def save_ai_interview_questions(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)
    if not _is_tech_job(job):
        abort(400, description='AI Interviews are available for technology roles only.')
    questions = _question_list(request.form.getlist('questions'))
    if not 5 <= len(questions) <= 10:
        flash('Finalize between 5 and 10 questions.', 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))
    try:
        config = _ai_interview_config(request.form)
    except ValueError as error:
        flash(str(error), 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))
    if len(questions) != config['question_count']:
        flash('The number of saved questions must match the configured question count.', 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))
    InterviewQuestionSet.query.filter_by(job_id=job.id, is_active=True).update({'is_active': False})
    question_set = InterviewQuestionSet(job_id=job.id, questions=json.dumps(questions), config=json.dumps(config), is_active=True)
    db.session.add(question_set)
    db.session.commit()
    flash('Question set saved.', 'success')
    return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))


@main.route('/recruiter/interviews/<int:job_id>/invite', methods=['POST'])
@role_required('recruiter')
def invite_ai_interviews(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)
    question_set = InterviewQuestionSet.query.filter_by(job_id=job.id, is_active=True).order_by(InterviewQuestionSet.created_at.desc()).first()
    if question_set is None:
        flash('Save a finalized question set before inviting candidates.', 'warning')
        return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))
    application_ids = {int(value) for value in request.form.getlist('application_ids') if value.isdigit()}
    invited_count = 0
    email_count = 0
    for application in Application.query.filter(Application.job_id == job.id, Application.id.in_(application_ids)).all():
        existing = (Interview.query.filter_by(application_id=application.id, question_set_id=question_set.id)
                    .filter(Interview.status.in_({'Invited', 'Scheduled', 'Rescheduled', 'In Progress'}))
                    .first())
        if existing:
            continue
        try:
            config = json.loads(question_set.config or '{}')
        except (TypeError, ValueError):
            config = {}
        interview = Interview(application_id=application.id, interviewer_id=g.user.id, scheduled_at=datetime.utcnow(), interview_type='AI Interview', interview_round=config.get('interview_type', 'Technical'), duration_minutes=config.get('duration_minutes', 30))
        interview.question_set_id = question_set.id
        interview.questions = question_set.questions
        interview.config = json.dumps(config)
        interview.status = 'Invited'
        interview.access_granted_at = datetime.utcnow()
        interview.responses = None
        interview.follow_up_count = 0
        db.session.add(interview)
        application.interview_access = 'granted'
        _set_application_status(application, 'Interview')
        email_count += int(_notify_interview(
            interview, f'AI interview invitation: {job.title}',
            f'You are invited to complete an AI interview for {job.title}. Start here: '
            f"{url_for('main.student_interview', application_id=application.id, _external=True)}"
        ))
        invited_count += 1
    db.session.commit()
    if not invited_count:
        flash('Select at least one candidate who does not already have an active invitation.', 'warning')
    elif email_count < invited_count:
        flash(f'AI interview access granted to {invited_count} candidate(s). {email_count} email(s) sent; configure SMTP to deliver the rest.', 'warning')
    else:
        flash(f'AI interview invitations sent to {invited_count} candidate(s).', 'success')
    return redirect(url_for('main.recruiter_interviews_job', job_id=job.id))


@main.route('/recruiter/interviews/<int:job_id>/revoke/<int:application_id>', methods=['POST'])
@role_required('recruiter')
def revoke_ai_interview(job_id, application_id):
    application = _recruiter_application_or_404(application_id)
    if application.job_id != job_id:
        abort(404)
    interview = (Interview.query.filter_by(application_id=application.id).filter(Interview.question_set_id.isnot(None)).order_by(Interview.created_at.desc()).first())
    if interview and interview.status == 'Invited':
        interview.status = 'Revoked'
        db.session.commit()
    return redirect(url_for('main.recruiter_interviews_job', job_id=job_id))


@main.route('/interviews')
@role_required('recruiter')
def interviews():
    jobs = Job.query.filter_by(user_id=g.user.id).order_by(Job.title.asc()).all()
    applications = Application.query.join(Job).filter(Job.user_id == g.user.id).all()
    interviewers = User.query.filter_by(company_name=g.user.company_name).order_by(User.first_name.asc()).all()
    return render_template('interviews.html', jobs=jobs, applications=applications, interviewers=interviewers)

def _interview_payload(interview):
    application = interview.application
    candidate = application.user
    job = application.job
    feedback = interview.feedback
    return {
        'id': interview.id,
        'application_id': application.id,
        'candidate': {
            'id': candidate.id,
            'name': f'{candidate.first_name} {candidate.last_name}',
            'email': candidate.email,
            'photo': uploaded_media_url('photos', candidate.profile_photo) if candidate.profile_photo else url_for('static', filename='images/default-profile.png'),
            'cv_file': candidate.cv_file,
        },
        'job': {'id': job.id, 'title': job.title},
        'interviewer': {'id': interview.interviewer.id, 'name': f'{interview.interviewer.first_name} {interview.interviewer.last_name}', 'email': interview.interviewer.email},
        'interview_type': interview.interview_type,
        'interview_round': interview.interview_round,
        'scheduled_at': interview.scheduled_at.isoformat(),
        'date': interview.scheduled_at.strftime('%Y-%m-%d'),
        'time': interview.scheduled_at.strftime('%H:%M'),
        'duration_minutes': interview.duration_minutes,
        'meeting_link': interview.meeting_link or '',
        'interviewer_names': interview.interviewer_names or '',
        'scheduled_timezone': interview.scheduled_timezone or 'UTC',
        'notes': interview.notes or '',
        'status': interview.status,
        'decision': interview.decision,
        'feedback': {
            'technical_skills': feedback.technical_skills,
            'communication': feedback.communication,
            'problem_solving': feedback.problem_solving,
            'overall_rating': feedback.overall_rating,
            'comments': feedback.comments,
            'recommendation': feedback.recommendation,
        } if feedback else None,
    }

@main.route('/api/interviews', methods=['GET'])
@api_role_required('recruiter')
def api_interviews():
    query = Interview.query.join(Application).join(Job).filter(Job.user_id == g.user.id)
    search = request.args.get('search', '').strip()
    status = request.args.get('status', '').strip()
    job_id = request.args.get('job_id', type=int)
    interviewer_id = request.args.get('interviewer_id', type=int)
    candidate_id = request.args.get('candidate_id', type=int)
    date = request.args.get('date', '').strip()
    if search:
        term = f'%{search}%'
        query = query.join(User, Application.user_id == User.id).filter(db.or_(User.first_name.ilike(term), User.last_name.ilike(term), Job.title.ilike(term)))
    if status in INTERVIEW_STATUSES:
        query = query.filter(Interview.status == status)
    if job_id:
        query = query.filter(Application.job_id == job_id)
    if interviewer_id:
        query = query.filter(Interview.interviewer_id == interviewer_id)
    if candidate_id:
        query = query.filter(Application.user_id == candidate_id)
    if date:
        try:
            day = datetime.strptime(date, '%Y-%m-%d')
            query = query.filter(Interview.scheduled_at >= day, Interview.scheduled_at < day + timedelta(days=1))
        except ValueError:
            return jsonify({'error': 'Invalid date filter.'}), 400
    sort = request.args.get('sort', 'scheduled_at')
    query = query.order_by(Interview.status.asc() if sort == 'status' else Interview.scheduled_at.asc())
    page = max(request.args.get('page', 1, type=int), 1)
    per_page = min(max(request.args.get('per_page', 10, type=int), 1), 50)
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    items = [_interview_payload(item) for item in pagination.items]
    now = datetime.now()
    all_interviews = Interview.query.join(Application).join(Job).filter(Job.user_id == g.user.id).all()
    return jsonify({'items': items, 'pagination': {'page': page, 'pages': pagination.pages, 'total': pagination.total, 'per_page': per_page}, 'summary': {
        'total': len(all_interviews),
        'upcoming': sum(item.scheduled_at >= now and item.status in {'Scheduled', 'Rescheduled'} for item in all_interviews),
        'completed': sum(item.status == 'Completed' for item in all_interviews),
        'pending_feedback': sum(item.status == 'Completed' and item.feedback is None for item in all_interviews),
    }})

@main.route('/api/interviews', methods=['POST'])
@api_role_required('recruiter')
def create_interview_api():
    try:
        application_id, interviewer_id, scheduled_at, duration = _parse_interview_payload(request.get_json(silent=True) or {})
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    application = get_model_or_404(Application, application_id)
    if application.job.user_id != g.user.id:
        return jsonify({'error': 'You can only schedule interviews for your own jobs.'}), 403
    interviewer = db.session.get(User, interviewer_id)
    if interviewer is None or interviewer.company_name != g.user.company_name:
        return jsonify({'error': 'Interviewer is not available for this organization.'}), 403
    interview = Interview(application=application, interviewer=interviewer, scheduled_at=scheduled_at, duration_minutes=duration, interview_type=request.json['interview_type'], interview_round=request.json['interview_round'], meeting_link=request.json.get('meeting_link', '').strip(), notes=request.json.get('notes', '').strip(), notes_visible=bool(request.json.get('notes_visible', False)))
    db.session.add(interview)
    _set_application_status(application, 'Interview')
    db.session.commit()
    email_sent = _notify_interview(interview, f'Interview scheduled: {application.job.title}', f'Your interview for {application.job.title} is scheduled for {scheduled_at:%B %d, %Y at %H:%M}.')
    return jsonify({'interview': _interview_payload(interview), 'email_sent': email_sent}), 201

@main.route('/api/interviews/<int:interview_id>', methods=['PATCH'])
@api_role_required('recruiter')
def update_interview_api(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if not _interview_owner(interview):
        return jsonify({'error': 'You do not have permission to update this interview.'}), 403
    payload = request.get_json(silent=True) or {}
    if payload.get('status') and payload['status'] not in INTERVIEW_STATUSES:
        return jsonify({'error': 'Invalid interview status.'}), 400
    if payload.get('decision') and payload['decision'] not in INTERVIEW_DECISIONS:
        return jsonify({'error': 'Invalid hiring decision.'}), 400
    if any(key in payload for key in ('date', 'time', 'interviewer_id')):
        merged = {'application_id': interview.application_id, 'interviewer_id': payload.get('interviewer_id', interview.interviewer_id), 'interview_type': payload.get('interview_type', interview.interview_type), 'interview_round': payload.get('interview_round', interview.interview_round), 'date': payload.get('date', interview.scheduled_at.strftime('%Y-%m-%d')), 'time': payload.get('time', interview.scheduled_at.strftime('%H:%M')), 'duration_minutes': payload.get('duration_minutes', interview.duration_minutes)}
        try:
            _, interviewer_id, scheduled_at, duration = _parse_interview_payload(merged, interview)
        except ValueError as error:
            return jsonify({'error': str(error)}), 400
        interviewer = db.session.get(User, interviewer_id)
        if interviewer is None or interviewer.company_name != g.user.company_name:
            return jsonify({'error': 'Interviewer is not available for this organization.'}), 403
        interview.interviewer_id, interview.scheduled_at, interview.duration_minutes = interviewer_id, scheduled_at, duration
    for key in ('status', 'decision', 'interview_type', 'interview_round', 'meeting_link', 'notes'):
        if key in payload:
            setattr(interview, key, payload[key])
    if 'notes_visible' in payload:
        interview.notes_visible = bool(payload['notes_visible'])
    if interview.status in {'Scheduled', 'Rescheduled'}:
        _set_application_status(interview.application, 'Interview')
    db.session.commit()
    return jsonify({'interview': _interview_payload(interview)})

@main.route('/api/interviews/<int:interview_id>/cancel', methods=['POST'])
@api_role_required('recruiter')
def cancel_interview_api(interview_id):
    return update_interview_api(interview_id)

@main.route('/api/interviews/<int:interview_id>/feedback', methods=['POST'])
@api_role_required('recruiter')
def interview_feedback_api(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if not _interview_owner(interview):
        return jsonify({'error': 'You do not have permission to add feedback.'}), 403
    payload = request.get_json(silent=True) or {}
    try:
        ratings = {key: int(payload[key]) for key in ('technical_skills', 'communication', 'problem_solving', 'overall_rating')}
    except (KeyError, TypeError, ValueError):
        return jsonify({'error': 'All rating fields are required.'}), 400
    if any(value < 1 or value > 5 for value in ratings.values()) or not str(payload.get('comments', '')).strip() or payload.get('recommendation') not in INTERVIEW_DECISIONS:
        return jsonify({'error': 'Ratings must be 1-5, comments are required, and recommendation must be valid.'}), 400
    feedback = interview.feedback or InterviewFeedback(interview=interview)
    for key, value in ratings.items():
        setattr(feedback, key, value)
    feedback.comments = payload['comments'].strip()
    feedback.recommendation = payload['recommendation']
    interview.status = 'Completed'
    interview.decision = feedback.recommendation
    if feedback.recommendation == 'Selected':
        _set_application_status(interview.application, 'Offered')
    elif feedback.recommendation == 'Rejected':
        _set_application_status(interview.application, 'Rejected')
    db.session.add(feedback)
    db.session.commit()
    return jsonify({'interview': _interview_payload(interview)})

@main.route('/api/interviews/<int:interview_id>/candidate')
@api_role_required('recruiter')
def interview_candidate_api(interview_id):
    interview = get_model_or_404(Interview, interview_id)
    if not _interview_owner(interview):
        return jsonify({'error': 'You do not have permission to view this candidate.'}), 403
    candidate = interview.application.user
    return jsonify({'candidate': _interview_payload(interview)['candidate'], 'application': {'id': interview.application.id, 'status': interview.application.status, 'applied_at': interview.application.timestamp.isoformat(), 'message': interview.application.message}, 'job': {'title': interview.application.job.title, 'description': interview.application.job.description}, 'interviews': [_interview_payload(item) for item in interview.application.interviews]})

@main.route('/resume-screening')
@role_required('recruiter')
def resume_screening():
    jobs = Job.query.filter_by(user_id=g.user.id).all()
    return render_template('resume_screening.html', jobs=jobs)

@main.route('/resume-screening/analyze', methods=['POST'])
@role_required('recruiter')
def analyze_resume():
    resume = request.files.get('resume')
    job_description = request.form.get('job_description', '').strip()
    if resume is None or not resume.filename:
        return jsonify({'error': 'Upload a PDF or TXT resume.'}), 400
    if len(job_description) < 80:
        return jsonify({'error': 'Add a detailed job description of at least 80 characters.'}), 400

    filename = secure_filename(resume.filename)
    extension = os.path.splitext(filename)[1].lower()
    if extension not in {'.pdf', '.txt'}:
        return jsonify({'error': 'Only PDF and TXT resumes are supported.'}), 400

    try:
        if extension == '.pdf':
            with pdfplumber.open(resume.stream) as pdf:
                resume_text = '\n'.join(page.extract_text() or '' for page in pdf.pages)
        else:
            resume_text = resume.read().decode('utf-8', errors='ignore')
    except Exception:
        return jsonify({'error': 'The resume could not be read. Try a text-based PDF or TXT file.'}), 422

    if not resume_text.strip():
        return jsonify({'error': 'No readable text was found in this resume.'}), 422

    # Keep protected attributes out of the initial credentials-based analysis.
    protected_patterns = [
        r'(?im)^.*\b(?:date of birth|dob|birthday|age|gender|sex|marital status|nationality)\b.*$',
        r'(?im)^.*\b(?:photo|photograph|headshot)\b.*$',
    ]
    screened_text = resume_text
    for pattern in protected_patterns:
        screened_text = re.sub(pattern, '', screened_text)
    screened_text = re.sub(r'\s+', ' ', screened_text).strip()

    job_terms = set(re.findall(r'[a-zA-Z][a-zA-Z+#.-]{2,}', job_description.lower()))
    resume_terms = set(re.findall(r'[a-zA-Z][a-zA-Z+#.-]{2,}', screened_text.lower()))
    matched_terms = sorted(job_terms & resume_terms)
    word_count = len(screened_text.split())
    saved_name = f"screened_{uuid.uuid4().hex}_{filename}"
    save_upload('cv', saved_name, resume)

    return jsonify({
        'filename': filename,
        'word_count': word_count,
        'matched_terms': matched_terms[:18],
        'protected_fields_excluded': ['age', 'gender', 'photo', 'nationality', 'marital status'],
        'historical_context_received': bool(request.form.get('historical_context', '').strip()),
        'ats_destination': request.form.get('ats_destination', 'none'),
        'message': 'Resume uploaded and prepared for credentials-based screening.'
    })

@main.route('/get_job_data/<int:job_id>')
@role_required('recruiter')
def get_job_data(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)

    applications = Application.query.filter_by(job_id=job_id).all()
    candidates = []
    ages = []
    questions_responses = []

    for app in applications:
        candidate = db.session.get(User, app.user_id)
        feedback_data = mongo_safe_find_one({'application_id': str(app.id)})
        if feedback_data is None:
            feedback_data = {'feedback': []}
        total_score = sum(fb['score'] for fb in feedback_data.get('feedback', []) if fb['score'] is not None)

        # Calculate age from birthday
        try:
            birthday = datetime.strptime(candidate.birthday, "%Y-%m-%d")
            today = datetime.now()
            age = today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))
        except ValueError:
            age = None  # or set a default value if the birthday format is incorrect

        if age is not None:
            ages.append(age)

        candidates.append({
            'name': f"{candidate.first_name} {candidate.last_name}",
            'score': total_score,
            'app_id': app.id  # Store app ID for later use
        })

        # Add questions and responses
        if feedback_data:
            for feedback in feedback_data.get('feedback', []):
                # Handle None score values by setting them to 0
                score = feedback.get('score', 0) or 0
                questions_responses.append({
                    'question': feedback.get('question', ''),
                    'response': feedback.get('response', ''),
                    'score': score
                })

    # Sort candidates by score and select the top 3
    top_candidates = sorted(candidates, key=lambda x: x['score'], reverse=True)[:3]

    # Add similarity score for top 3 candidates
    for candidate in top_candidates:
        app = db.session.get(Application, candidate['app_id'])
        try:
            similarity_score = float(app.message)
        except ValueError:
            similarity_score = 0.0  # Default value if conversion fails

        candidate['similarity'] = similarity_score  # Add similarity score to top candidates

    # Prepare data for both top candidates and all candidates
    all_candidates = [{'name': c['name'], 'totalScore': c['score'], 'app_id': c['app_id']} for c in candidates]
    scores = [{'name': c['name'], 'totalScore': c['score'], 'similarity': c.get('similarity', 0)} for c in top_candidates]

    return jsonify({
        'topCandidates': top_candidates,
        'allCandidates': all_candidates,
        'scores': scores,
        'ages': ages,
        'questionsResponses': sorted(questions_responses, key=lambda x: x['score'], reverse=True)
    })


@main.route('/recruiter/screening/application/<int:application_id>/shortlist', methods=['POST'])
@role_required('recruiter')
def shortlist_application(application_id):
    application = get_model_or_404(Application, application_id)
    if application.job.user_id != g.user.id:
        abort(403)
    _set_application_status(application, 'Under Review')
    db.session.commit()
    flash('Candidate moved to the shortlist.', 'success')
    return redirect(request.referrer or url_for('main.resume_screening'))


@main.route('/recruiter/screening/<int:job_id>/compare')
@role_required('recruiter')
def compare_resumes(job_id):
    job = get_model_or_404(Job, job_id)
    if job.user_id != g.user.id:
        abort(403)
    raw_ids = request.args.getlist('application_ids')
    if len(raw_ids) == 1 and ',' in raw_ids[0]:
        raw_ids = raw_ids[0].split(',')
    try:
        application_ids = {int(value) for value in raw_ids}
    except (TypeError, ValueError):
        application_ids = set()
    applications = Application.query.filter(Application.job_id == job.id, Application.id.in_(application_ids)).all() if application_ids else []
    if len(applications) < 2:
        flash('Select at least two applicants to compare.', 'warning')
        return redirect(url_for('main.resume_screening'))

    records = []
    for application in applications:
        candidate = application.user
        filename = application.submitted_resume or candidate.cv_file
        resume_text = ''
        if filename:
            resume_content = read_upload('cv', filename)
            if resume_content is not None:
                try:
                    resume_text = extract_resume_text(BytesIO(resume_content), filename)
                except (OSError, ValueError):
                    logging.warning('Could not read resume for application %s', application.id)
        feedback_data = mongo_safe_find_one({'application_id': str(application.id)}) or {}
        feedback_scores = [float(item.get('score', 0) or 0) for item in feedback_data.get('feedback', [])]
        score = application.ai_score or (sum(feedback_scores) / len(feedback_scores) / 10 if feedback_scores else 0)
        records.append({
            'application_id': application.id,
            'name': f'{candidate.first_name} {candidate.last_name}',
            'email': candidate.email,
            'applied_at': application.timestamp,
            'resume_filename': filename,
            'score': score,
            'feedback': feedback_data.get('feedback', []),
            'resume_text': resume_text,
            'interviews': application.interviews,
        })
    comparison = rank_resume_comparison(records, job.description)
    return render_template('compare_resumes.html', job=job, comparison=comparison)
