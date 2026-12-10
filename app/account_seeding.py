import os
from werkzeug.security import generate_password_hash

from .models import User
from . import db


def _demo_password(role: str, default: str) -> str:
    return os.environ.get(f'DEMO_{role}_PASSWORD', default)


def seed_configured_accounts(app):
    """Create only explicitly configured accounts; never overwrite existing users."""
    demo_enabled = app.config.get('DEMO_ACCOUNTS_ENABLED', False)
    accounts = []

    admin_email = os.environ.get('ADMIN_EMAIL', '').strip().lower()
    admin_password = os.environ.get('ADMIN_PASSWORD', '')
    if admin_email and admin_password:
        accounts.append(('admin', 'Administrator', 'Account', 'SmartRecruit', admin_email, admin_password))

    if demo_enabled:
        accounts.extend([
            ('admin', 'Admin', 'SmartRecruit', 'SmartRecruit', 'admin@smartrecruit.com', _demo_password('ADMIN', 'Admin@SmartRecruit2026!')),
            ('recruiter', 'Priya', 'Nair', 'SmartRecruit Demo', 'recruiter@smartrecruit.com', _demo_password('RECRUITER', 'Recruiter@SmartRecruit2026!')),
            ('hiring_manager', 'Aditya', 'Kulkarni', 'SmartRecruit Demo', 'manager@smartrecruit.com', _demo_password('MANAGER', 'Manager@SmartRecruit2026!')),
            ('student', 'Arjun', 'Patel', 'Student', 'student1@smartrecruit.com', _demo_password('CANDIDATE_1', 'Student1@SmartRecruit2026!')),
            ('student', 'Meera', 'Singh', 'Student', 'student2@smartrecruit.com', _demo_password('CANDIDATE_2', 'Student2@SmartRecruit2026!')),
            ('student', 'Kabir', 'Verma', 'Student', 'student3@smartrecruit.com', _demo_password('CANDIDATE_3', 'Student3@SmartRecruit2026!')),
        ])

    for role, first_name, last_name, company_name, email, password in accounts:
        existing = User.query.filter_by(email=email).first()
        if existing is not None:
            continue
        db.session.add(User(
            first_name=first_name,
            last_name=last_name,
            company_name=company_name,
            email=email,
            phone_number='9000000000',
            birthday='1995-01-01',
            password=generate_password_hash(password),
            role=role,
            is_active=True,
            is_demo=email.endswith('@smartrecruit.com'),
        ))
    db.session.commit()
