import os
import tempfile
import unittest
from io import BytesIO
from unittest.mock import patch


database_fd, database_path = tempfile.mkstemp(suffix='.db')
os.close(database_fd)
os.environ['DATABASE_URL'] = f'sqlite:///{database_path}'
os.environ['SESSION_TYPE'] = 'secure_cookie'
os.environ['ENABLE_INTERVIEW_REMINDERS'] = 'false'

from app import create_app, db
from app.models import User, Job, SavedJob
from app.storage import delete_upload, read_upload, save_upload
from app.deployment_status import get_deployment_status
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
        from app import app as wsgi_application
        if wsgi_application._application is not None:
            with wsgi_application._application.app_context():
                db.session.remove()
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
                User(
                    first_name='Test',
                    last_name='Manager',
                    company_name='Example Co',
                    email='manager@example.com',
                    phone_number='1234567890',
                    birthday='1985-01-01',
                    password=generate_password_hash('password123'),
                    role='hiring_manager',
                ),
            ])
            db.session.commit()

    def test_health_endpoint(self):
        response = self.app.test_client().get('/healthz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['status'], 'ok')
        self.assertEqual(response.get_json()['checks']['database'], 'ok')
        self.assertEqual(response.get_json()['checks']['object_storage'], 'ok')

    def test_existing_gunicorn_app_entrypoint_serves_health(self):
        from app import app as wsgi_application
        from werkzeug.test import Client
        from werkzeug.wrappers import Response

        response = Client(wsgi_application, Response).get('/healthz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['status'], 'ok')

    def test_local_upload_storage_round_trip(self):
        filename = 'deployment-storage-test.txt'
        with self.app.app_context():
            save_upload('cv', filename, b'resume text', 'text/plain')
            self.assertEqual(read_upload('cv', filename), b'resume text')
            delete_upload('cv', filename)
            self.assertIsNone(read_upload('cv', filename))

    def test_s3_upload_storage_uses_bucket_and_private_object_keys(self):
        filename = 'resume.txt'
        with self.app.app_context():
            self.app.config.update(
                STORAGE_BACKEND='s3',
                S3_ENDPOINT_URL='https://account.r2.cloudflarestorage.com',
                S3_BUCKET='candidate-files',
                S3_ACCESS_KEY_ID='test-access',
                S3_SECRET_ACCESS_KEY='test-secret',
            )
            with patch('boto3.client') as client_factory:
                client = client_factory.return_value
                client.get_object.return_value = {'Body': BytesIO(b'private resume')}
                save_upload('cv', filename, b'private resume', 'text/plain')
                self.assertEqual(read_upload('cv', filename), b'private resume')
                client.put_object.assert_called_once()
                self.assertEqual(client.put_object.call_args.kwargs['Bucket'], 'candidate-files')
                self.assertEqual(client.put_object.call_args.kwargs['Key'], 'cv/resume.txt')
                self.assertEqual(client.put_object.call_args.kwargs['Body'], b'private resume')
                self.assertEqual(client_factory.call_args.kwargs['aws_secret_access_key'], 'test-secret')
            self.app.extensions.pop('upload_s3_client', None)
            self.app.config['STORAGE_BACKEND'] = 'local'

    def test_profile_uploads_use_storage_and_resume_access_is_owner_only(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        response = client.post('/student/profile', data={
            'resume': (BytesIO(b'candidate resume text'), 'resume.txt'),
            'profile_photo': (BytesIO(b'fake image bytes'), 'profile.png'),
        }, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            student = User.query.filter_by(email='student@example.com').first()
            cv_filename = student.cv_file
            photo_filename = student.profile_photo
            self.assertEqual(read_upload('cv', cv_filename), b'candidate resume text')
            self.assertEqual(read_upload('photos', photo_filename), b'fake image bytes')
        self.assertEqual(client.get('/account/resume').data, b'candidate resume text')
        self.assertEqual(client.get(f'/media/photos/{photo_filename}').data, b'fake image bytes')
        client.get('/logout')
        self.assertEqual(client.get(f'/media/photos/{photo_filename}').status_code, 404)
        with self.app.app_context():
            delete_upload('cv', cv_filename)
            delete_upload('photos', photo_filename)

    def test_role_dashboards_render(self):
        for email, path in (
            ('admin@example.com', '/admin'),
            ('recruiter@example.com', '/dashboard'),
            ('manager@example.com', '/hiring-manager/dashboard'),
            ('student@example.com', '/student'),
        ):
            client = self.app.test_client()
            client.post('/sign', data={
                'action': 'signin',
                'email': email,
                'password': 'password123',
            })
            response = client.get(path)
            self.assertEqual(response.status_code, 200, f'{email} dashboard failed')

    def test_production_refuses_ephemeral_storage_and_sqlite(self):
        with patch.dict(os.environ, {'APP_ENV': 'production', 'SECRET_KEY': 'test-secret'}):
            with self.assertRaisesRegex(RuntimeError, 'persistent PostgreSQL'):
                create_app()

    def test_admin_deployment_page_shows_status_without_fake_success(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'admin@example.com',
            'password': 'password123',
        })
        with patch('app.deployment_status._github_workflow_runs', return_value=([], None)):
            response = client.get('/admin?section=deployment')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Application status', response.data)
        self.assertIn(b'Open Render Dashboard', response.data)
        self.assertNotIn(b'Deployment successful', response.data)

    def test_render_deployment_status_reports_unconfigured_not_success(self):
        with self.app.app_context(), patch(
            'app.deployment_status._github_workflow_runs',
            return_value=([], None),
        ):
            status = get_deployment_status()
        self.assertEqual(status['application_status'], 'unknown')
        self.assertIsNone(status['public_url'])
        self.assertIsNone(status['latest_deployment'])
        self.assertIsNotNone(status['render_error'])

    def test_render_deployment_status_reports_failed_build_and_last_success(self):
        responses = [
            {'status': 'live'},
            [
                {'deploy': {
                    'id': 'dpl-failed',
                    'status': 'build_failed',
                    'createdAt': '2026-12-01T10:00:00Z',
                    'commit': {'id': 'bad123', 'message': 'Broken build'},
                }},
                {'deploy': {
                    'id': 'dpl-live',
                    'status': 'live',
                    'createdAt': '2026-11-30T10:00:00Z',
                    'commit': {'id': 'good123', 'message': 'Last healthy deploy'},
                }},
            ],
            {'workflow_runs': [{
                'name': 'deployment-check',
                'status': 'completed',
                'conclusion': 'failure',
                'created_at': '2026-12-01T10:00:00Z',
                'html_url': 'https://github.com/Lakshmikant992/SmartRecruit_LLM/actions/runs/1',
            }]},
        ]
        with self.app.app_context():
            old_config = {
                key: self.app.config.get(key)
                for key in ('RENDER_SERVICE_ID', 'RENDER_API_KEY', 'PUBLIC_BASE_URL')
            }
            self.app.config.update(
                RENDER_SERVICE_ID='srv-test',
                RENDER_API_KEY='server-only-test-key',
                PUBLIC_BASE_URL='https://smartrecruit.onrender.com',
            )
            try:
                with patch('app.deployment_status._request_json', side_effect=responses):
                    status = get_deployment_status()
            finally:
                self.app.config.update(old_config)
        self.assertEqual(status['latest_deployment']['status'], 'build_failed')
        self.assertEqual(status['last_successful_deployment']['id'], 'dpl-live')
        self.assertIsNotNone(status['failure_notification'])
        self.assertNotIn('server-only-test-key', repr(status))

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
