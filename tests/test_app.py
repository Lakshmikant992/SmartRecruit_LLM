import os
import tempfile
import unittest


database_fd, database_path = tempfile.mkstemp(suffix='.db')
os.close(database_fd)
os.environ['DATABASE_URL'] = f'sqlite:///{database_path}'
os.environ['SESSION_TYPE'] = 'secure_cookie'
os.environ['ENABLE_INTERVIEW_REMINDERS'] = 'false'

from app import create_app, db
from app.models import User, Job, SavedJob
from werkzeug.security import generate_password_hash


class ApplicationBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        if os.path.exists(database_path):
            os.remove(database_path)

    def setUp(self):
        with self.app.app_context():
            db.drop_all()
            db.create_all()
            db.session.add_all([
                User(
                    first_name='Test',
                    last_name='Student',
                    company_name='Student',
                    email='student@example.com',
                    phone_number='1234567890',
                    birthday='2000-01-01',
                    password=generate_password_hash('password123'),
                    role='student',
                ),
                User(
                    first_name='Test',
                    last_name='Recruiter',
                    company_name='Example Co',
                    email='recruiter@example.com',
                    phone_number='1234567890',
                    birthday='1990-01-01',
                    password=generate_password_hash('password123'),
                    role='recruiter',
                ),
                User(
                    first_name='Test',
                    last_name='Admin',
                    company_name='Example Co',
                    email='admin@example.com',
                    phone_number='1234567890',
                    birthday='1985-01-01',
                    password=generate_password_hash('password123'),
                    role='admin',
                ),
            ])
            db.session.commit()

    def test_health_endpoint(self):
        response = self.app.test_client().get('/healthz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['status'], 'ok')

    def test_public_signup_rejects_admin_role(self):
        client = self.app.test_client()
        response = client.post('/sign', data={
            'action': 'signup',
            'first_name': 'New',
            'last_name': 'Admin',
            'role': 'admin',
            'company_name': 'Example Co',
            'email': 'newadmin@example.com',
            'phone_number': '1234567890',
            'birthday': '1988-01-01',
            'password': 'password123',
            'confirm_password': 'password123',
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            self.assertIsNone(User.query.filter_by(email='newadmin@example.com').first())

    def test_admin_signin_routes_to_admin_dashboard(self):
        client = self.app.test_client()
        response = client.post('/sign', data={
            'action': 'signin',
            'email': 'admin@example.com',
            'password': 'password123',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/admin'))

    def test_student_cannot_access_recruiter_screening(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        response = client.get('/resume-screening')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/student/jobs', response.headers['Location'])

    def test_student_can_save_and_unsave_job(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        with self.app.app_context():
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            job = Job(
                title='Python Developer',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs.',
                salary='600000',
                job_type='Full-time',
                job_role='Engineering',
                user_id=recruiter.id,
                is_open=True,
            )
            db.session.add(job)
            db.session.commit()
            job_id = job.id

        response = client.post(f'/student/jobs/{job_id}/save')
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            student = User.query.filter_by(email='student@example.com').first()
            self.assertIsNotNone(SavedJob.query.filter_by(user_id=student.id, job_id=job_id).first())

        response = client.post(f'/student/jobs/{job_id}/save')
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            student = User.query.filter_by(email='student@example.com').first()
            self.assertIsNone(SavedJob.query.filter_by(user_id=student.id, job_id=job_id).first())

    def test_expired_reset_token_is_rejected(self):
        client = self.app.test_client()
        response = client.get('/reset-password/not-a-valid-token')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/forgot-password', response.headers['Location'])


if __name__ == '__main__':
    unittest.main()
