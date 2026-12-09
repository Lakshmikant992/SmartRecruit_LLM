import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    with tempfile.TemporaryDirectory(prefix='smartrecruit-e2e-') as temp_dir:
        os.environ['DATABASE_URL'] = f"sqlite:///{Path(temp_dir, 'portal.db')}"
        os.environ['SECRET_KEY'] = 'e2e-only-secret-not-for-deployment'
        os.environ['APP_ENV'] = 'development'
        os.environ['ENABLE_INTERVIEW_REMINDERS'] = 'false'
        os.environ['MONGO_URI'] = ''
        os.environ['API_TOKEN'] = ''
        os.environ['MAIL_SERVER'] = ''
        os.environ['SESSION_TYPE'] = 'secure_cookie'

        from app import create_app, db
        from app.models import Application, Job, User
        from werkzeug.security import generate_password_hash

        app = create_app()
        app.config.update(
            UPLOAD_FOLDER_CV=os.path.join(temp_dir, 'uploads', 'cv'),
            UPLOAD_FOLDER_PHOTOS=os.path.join(temp_dir, 'uploads', 'photos'),
            FEEDBACK_UPLOAD_FOLDER=os.path.join(temp_dir, 'feedback'),
        )
        os.makedirs(app.config['UPLOAD_FOLDER_CV'], exist_ok=True)
        os.makedirs(app.config['UPLOAD_FOLDER_PHOTOS'], exist_ok=True)
        os.makedirs(app.config['FEEDBACK_UPLOAD_FOLDER'], exist_ok=True)

        password = generate_password_hash('TestOnlyPassword123!')
        with app.app_context():
            admin = User(
                first_name='E2E',
                last_name='Admin',
                company_name='Example Co',
                email='admin@example.test',
                phone_number='5550000001',
                birthday='1985-01-01',
                password=password,
                role='admin',
            )
            recruiter = User(
                first_name='E2E',
                last_name='Recruiter',
                company_name='Example Co',
                email='recruiter@example.test',
                phone_number='5550000002',
                birthday='1990-01-01',
                password=password,
                role='recruiter',
            )
            manager = User(
                first_name='E2E',
                last_name='Manager',
                company_name='Example Co',
                email='manager@example.test',
                phone_number='5550000003',
                birthday='1988-01-01',
                password=password,
                role='hiring_manager',
            )
            other_manager = User(
                first_name='Other',
                last_name='Manager',
                company_name='Example Co',
                email='other-manager@example.test',
                phone_number='5550000004',
                birthday='1988-01-01',
                password=password,
                role='hiring_manager',
            )
            candidate = User(
                first_name='E2E',
                last_name='Candidate',
                company_name='Example University',
                email='candidate@example.test',
                phone_number='5550000005',
                birthday='2000-01-01',
                password=password,
                role='student',
            )
            other_candidate = User(
                first_name='Private',
                last_name='Candidate',
                company_name='Example University',
                email='other-candidate@example.test',
                phone_number='5550000006',
                birthday='2000-01-01',
                password=password,
                role='student',
            )
            db.session.add_all([
                admin,
                recruiter,
                manager,
                other_manager,
                candidate,
                other_candidate,
            ])
            db.session.flush()

            assigned_job = Job(
                title='Manager Assigned Test Role',
                location='Remote',
                experience='Mid level',
                job_type='Full-time',
                job_role='Engineering',
                description='Build Python services and REST APIs. Maintain SQL databases and write tests.',
                salary='120000',
                user_id=recruiter.id,
                hiring_manager_id=manager.id,
            )
            private_job = Job(
                title='Other Manager Private Role',
                location='Remote',
                experience='Mid level',
                job_type='Full-time',
                job_role='Engineering',
                description='Build and maintain data services.',
                salary='110000',
                user_id=recruiter.id,
                hiring_manager_id=other_manager.id,
            )
            application_job = Job(
                title='E2E Application Role',
                location='Remote',
                experience='Entry level',
                job_type='Full-time',
                job_role='Engineering',
                description='Python backend engineer builds REST APIs and maintains SQL databases, tests, and data workflows.',
                salary='95000',
                user_id=recruiter.id,
            )
            db.session.add_all([assigned_job, private_job, application_job])
            db.session.flush()
            db.session.add_all([
                Application(
                    user_id=candidate.id,
                    job_id=assigned_job.id,
                    message='Seeded application for manager visibility.',
                    ai_score=0.76,
                    status='Applied',
                ),
                Application(
                    id=9001,
                    user_id=other_candidate.id,
                    job_id=private_job.id,
                    message='Private application for ownership checks.',
                    ai_score=0.55,
                    status='Applied',
                ),
            ])
            db.session.commit()

        try:
            app.run(
                host='127.0.0.1',
                port=int(os.environ.get('PORT', '5017')),
                debug=False,
                use_reloader=False,
            )
        finally:
            with app.app_context():
                db.session.remove()
                db.engine.dispose()


if __name__ == '__main__':
    main()
