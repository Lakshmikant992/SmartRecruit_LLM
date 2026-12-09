import json
import os
import tempfile
import unittest
from datetime import datetime
from io import BytesIO
from unittest.mock import patch

from flask import current_app
from sqlalchemy.exc import IntegrityError


database_fd, database_path = tempfile.mkstemp(suffix='.db')
os.close(database_fd)
os.environ['DATABASE_URL'] = f'sqlite:///{database_path}'
os.environ['SESSION_TYPE'] = 'secure_cookie'
os.environ['ENABLE_INTERVIEW_REMINDERS'] = 'false'

from app import create_app, db
from app.models import Application, Interview, InterviewQuestionSet, User, Job, SavedJob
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
        components = response.get_json()['components']
        self.assertEqual(components['sql_database']['status'], 'HEALTHY')
        self.assertEqual(components['mongodb']['status'], 'NOT_CONFIGURED')
        self.assertEqual(components['ai']['status'], 'NOT_CONFIGURED')
        self.assertEqual(components['smtp']['status'], 'NOT_CONFIGURED')
        self.assertEqual(self.app.test_client().get('/health/db').get_json()['status'], 'HEALTHY')

    @patch('app.utils.requests.post')
    def test_interview_response_has_no_fabricated_score_without_ai_token(self, post):
        from app.utils import evaluate_interview_response

        with self.app.app_context():
            current_app.config['API_TOKEN'] = ''
            result = evaluate_interview_response(
                'Describe a relevant project.',
                'I built a production API with Python.',
                'Python API development',
            )

        self.assertIsNone(result['score'])
        self.assertEqual(result['source'], 'unavailable')
        post.assert_not_called()

    def test_sqlite_enforces_model_foreign_keys(self):
        with self.app.app_context():
            connection = db.engine.connect()
            try:
                self.assertEqual(connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one(), 1)
            finally:
                connection.close()

            db.session.add(Application(user_id=999, job_id=999, message=''))
            with self.assertRaises(IntegrityError):
                db.session.flush()
            db.session.rollback()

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

    def test_candidate_cannot_access_recruiter_interview_api(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })

        response = client.get('/api/interviews')

        self.assertEqual(response.status_code, 403)
        self.assertIn('permission', response.get_json()['error'])

    def test_recruiter_cannot_use_legacy_candidate_application_routes(self):
        with self.app.app_context():
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            candidate = User.query.filter_by(email='student@example.com').first()
            job = Job(
                title='Python Developer',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs.',
                salary='600000',
                user_id=recruiter.id,
            )
            db.session.add(job)
            db.session.flush()
            application = Application(user_id=candidate.id, job_id=job.id, message='')
            db.session.add(application)
            db.session.commit()
            job_id, application_id = job.id, application.id

        recruiter_client = self.app.test_client()
        recruiter_client.post('/sign', data={
            'action': 'signin',
            'email': 'recruiter@example.com',
            'password': 'password123',
        })

        apply_response = recruiter_client.get(f'/apply/{job_id}')
        self.assertEqual(apply_response.status_code, 302)
        self.assertIn('/dashboard', apply_response.headers['Location'])
        candidate_list_response = recruiter_client.get(f'/view_applications')
        self.assertEqual(candidate_list_response.status_code, 302)
        self.assertIn('/dashboard', candidate_list_response.headers['Location'])

        with self.app.app_context():
            self.assertEqual(Application.query.count(), 1)

        candidate_client = self.app.test_client()
        candidate_client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        response = candidate_client.post(f'/accept_application/{application_id}')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/student/jobs', response.headers['Location'])
        with self.app.app_context():
            self.assertEqual(db.session.get(Application, application_id).status, 'Applied')

    def test_deactivated_user_session_is_revoked_on_next_request(self):
        recruiter_client = self.app.test_client()
        recruiter_client.post('/sign', data={
            'action': 'signin',
            'email': 'recruiter@example.com',
            'password': 'password123',
        })
        admin_client = self.app.test_client()
        admin_client.post('/sign', data={
            'action': 'signin',
            'email': 'admin@example.com',
            'password': 'password123',
        })
        with self.app.app_context():
            recruiter_id = User.query.filter_by(email='recruiter@example.com').first().id

        admin_client.post(f'/admin/users/{recruiter_id}/toggle')
        response = recruiter_client.get('/dashboard')

        self.assertEqual(response.status_code, 302)
        self.assertIn('/sign', response.headers['Location'])
        with recruiter_client.session_transaction() as session_data:
            self.assertNotIn('user_id', session_data)

    def test_admin_cannot_create_user_without_password(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'admin@example.com',
            'password': 'password123',
        })

        response = client.post('/admin/users/save', data={
            'first_name': 'New',
            'last_name': 'Candidate',
            'email': 'new-candidate@example.com',
            'phone_number': '1234567890',
            'birthday': '2000-01-01',
            'role': 'student',
        })

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(User.query.filter_by(email='new-candidate@example.com').first())

    def test_recruiter_manager_assignment_limits_dashboard_applicants(self):
        recruiter_client = self.app.test_client()
        recruiter_client.post('/sign', data={
            'action': 'signin',
            'email': 'recruiter@example.com',
            'password': 'password123',
        })
        with self.app.app_context():
            manager_id = User.query.filter_by(email='manager@example.com').first().id
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            candidate = User.query.filter_by(email='student@example.com').first()
            recruiter_id = recruiter.id
            candidate_id = candidate.id
            other_manager = User(
                first_name='External',
                last_name='Manager',
                company_name='Other Co',
                email='external-manager@example.com',
                phone_number='1234567890',
                birthday='1985-01-01',
                password=generate_password_hash('password123'),
                role='hiring_manager',
            )
            db.session.add(other_manager)
            db.session.commit()
            other_manager_id = other_manager.id

        rejected_assignment = recruiter_client.post('/create_job', data={
            'title': 'Invalid manager assignment',
            'location': 'Remote',
            'experience': 'Mid level',
            'description': 'Build and maintain Python services and APIs for our platform.',
            'salary': '600000',
            'job_type': 'Full-time',
            'job_role': 'Engineering',
            'hiring_manager_id': str(other_manager_id),
        })
        self.assertEqual(rejected_assignment.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(Job.query.filter_by(title='Invalid manager assignment').first())

        response = recruiter_client.post('/create_job', data={
            'title': 'Manager-visible role',
            'location': 'Remote',
            'experience': 'Mid level',
            'description': 'Build and maintain Python services and APIs for our platform.',
            'salary': '600000',
            'job_type': 'Full-time',
            'job_role': 'Engineering',
            'hiring_manager_id': str(manager_id),
        })
        self.assertEqual(response.status_code, 302)

        with self.app.app_context():
            assigned_job = Job.query.filter_by(title='Manager-visible role').one()
            self.assertEqual(assigned_job.hiring_manager_id, manager_id)
            db.session.add(Application(user_id=candidate_id, job_id=assigned_job.id, message=''))
            unassigned_job = Job(
                title='Recruiter-only role',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter_id,
            )
            db.session.add(unassigned_job)
            db.session.flush()
            db.session.add(Application(user_id=candidate_id, job_id=unassigned_job.id, message=''))
            db.session.commit()

        manager_client = self.app.test_client()
        manager_client.post('/sign', data={
            'action': 'signin',
            'email': 'manager@example.com',
            'password': 'password123',
        })
        response = manager_client.get('/hiring-manager/dashboard')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Manager-visible role', response.data)
        self.assertIn(b'Test Student', response.data)
        self.assertNotIn(b'Recruiter-only role', response.data)
        self.assertEqual(
            manager_client.get('/recruiter/applications').status_code,
            302,
        )

    def test_recruiter_can_assign_hiring_manager_when_organization_has_none(self):
        with self.app.app_context():
            recruiter = User(
                first_name='Empty',
                last_name='Organization',
                company_name='New Organization',
                email='empty-org-recruiter@example.com',
                phone_number='1234567890',
                birthday='1990-01-01',
                password=generate_password_hash('password123'),
                role='recruiter',
            )
            manager = User(
                first_name='Available',
                last_name='Manager',
                company_name='Existing Organization',
                email='available-manager@example.com',
                phone_number='1234567890',
                birthday='1985-01-01',
                password=generate_password_hash('password123'),
                role='hiring_manager',
            )
            db.session.add_all([recruiter, manager])
            db.session.commit()
            recruiter_id = recruiter.id
            manager_id = manager.id

        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'empty-org-recruiter@example.com',
            'password': 'password123',
        })
        page = client.get('/create_job')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'available-manager@example.com', page.data)

        response = client.post('/create_job', data={
            'title': 'Cross organization assignment role',
            'location': 'Remote',
            'experience': 'Mid level',
            'description': 'Build and maintain Python services and APIs for a cross-organizational portal.',
            'salary': '600000',
            'job_type': 'Full-time',
            'job_role': 'Engineering',
            'hiring_manager_id': str(manager_id),
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            job = Job.query.filter_by(title='Cross organization assignment role').one()
            self.assertEqual(job.user_id, recruiter_id)
            self.assertEqual(job.hiring_manager_id, manager_id)

    def test_admin_reassignment_requires_recruiter_to_own_selected_job(self):
        with self.app.app_context():
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            candidate = User.query.filter_by(email='student@example.com').first()
            other_recruiter = User(
                first_name='Other',
                last_name='Recruiter',
                company_name='Other Co',
                email='other-recruiter@example.com',
                phone_number='1234567890',
                birthday='1990-01-01',
                password=generate_password_hash('password123'),
                role='recruiter',
            )
            job = Job(
                title='Owned role',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter.id,
            )
            db.session.add_all([other_recruiter, job])
            db.session.flush()
            application = Application(user_id=candidate.id, job_id=job.id, message='')
            db.session.add(application)
            db.session.commit()
            job_id, application_id, other_recruiter_id = job.id, application.id, other_recruiter.id

        admin_client = self.app.test_client()
        admin_client.post('/sign', data={
            'action': 'signin',
            'email': 'admin@example.com',
            'password': 'password123',
        })
        response = admin_client.post(
            f'/admin/applications/{application_id}/reassign',
            data={'job_id': str(job_id), 'recruiter_id': str(other_recruiter_id)},
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(db.session.get(Application, application_id).job_id, job_id)

    def test_candidate_cannot_apply_to_closed_job_or_reupload_duplicate(self):
        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        with self.app.app_context():
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            candidate = User.query.filter_by(email='student@example.com').first()
            closed_job = Job(
                title='Closed role',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter.id,
                is_open=False,
            )
            open_job = Job(
                title='Open role',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter.id,
            )
            db.session.add_all([closed_job, open_job])
            db.session.flush()
            duplicate = Application(user_id=candidate.id, job_id=open_job.id, message='')
            db.session.add(duplicate)
            db.session.commit()
            closed_job_id, open_job_id = closed_job.id, open_job.id

        closed_response = client.post(f'/student/apply/{closed_job_id}')
        self.assertEqual(closed_response.status_code, 302)
        self.assertIn(f'/student/job/{closed_job_id}', closed_response.headers['Location'])

        with patch('app.routes.save_upload') as save_upload:
            duplicate_response = client.post(
                f'/student/apply/{open_job_id}',
                data={'resume': (BytesIO(b'duplicate resume'), 'resume.txt')},
                content_type='multipart/form-data',
            )
        self.assertEqual(duplicate_response.status_code, 302)
        save_upload.assert_not_called()
        with self.app.app_context():
            self.assertEqual(Application.query.count(), 1)

    def test_candidate_application_stores_resume_and_screening_score(self):
        with self.app.app_context():
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            candidate = User.query.filter_by(email='student@example.com').first()
            job = Job(
                title='Screening role',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter.id,
            )
            db.session.add(job)
            db.session.commit()
            job_id, candidate_id = job.id, candidate.id

        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        with patch('app.routes.save_upload'), \
                patch('app.routes.read_upload', return_value=b'resume bytes'), \
                patch('app.routes.extract_resume_text', return_value='Python developer experience'), \
                patch('app.routes.evaluate_cv', return_value=(True, 0.85)):
            response = client.post(
                f'/student/apply/{job_id}',
                data={'resume': (BytesIO(b'resume bytes'), 'candidate.txt'), 'cover_note': 'Interested.'},
                content_type='multipart/form-data',
            )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            application = Application.query.filter_by(user_id=candidate_id, job_id=job_id).one()
            self.assertEqual(application.status, 'Applied')
            self.assertEqual(application.ai_score, 0.85)
            self.assertTrue(application.submitted_resume.startswith(f'student_{candidate_id}_'))

    def test_final_ai_interview_answer_completes_interview_and_updates_history(self):
        with self.app.app_context():
            candidate = User.query.filter_by(email='student@example.com').first()
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            job = Job(
                title='Python Engineer',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter.id,
            )
            db.session.add(job)
            db.session.flush()
            application = Application(
                user_id=candidate.id,
                job_id=job.id,
                message='',
                status='Interview',
                interview_access='granted',
            )
            db.session.add(application)
            db.session.flush()
            question = 'Describe a Python service you built and how you tested it.'
            question_set = InterviewQuestionSet(
                job_id=job.id,
                questions=json.dumps([question]),
                config='{}',
            )
            db.session.add(question_set)
            db.session.flush()
            interview = Interview(
                application_id=application.id,
                interviewer_id=recruiter.id,
                interview_type='AI Interview',
                scheduled_at=datetime.utcnow(),
                duration_minutes=30,
                question_set_id=question_set.id,
                questions=json.dumps([question]),
                config='{}',
                status='In Progress',
                started_at=datetime.utcnow(),
            )
            db.session.add(interview)
            db.session.commit()
            application_id, interview_id = application.id, interview.id

        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'student@example.com',
            'password': 'password123',
        })
        report = {
            'overall_score': 80,
            'recommendation': 'Recommended',
            'source': 'AI',
        }
        with patch('app.routes.generate_interview_followup', return_value=None), \
                patch('app.routes.evaluate_interview_response', return_value={'score': 8, 'feedback': 'Clear example.'}), \
                patch('app.routes.evaluate_interview_transcript', return_value=report):
            response = client.post(
                f'/student/interview/{application_id}?interview_id={interview_id}',
                data={'question_index': '0', 'answer': 'I built and tested a Python API.'},
            )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            completed = db.session.get(Interview, interview_id)
            application = db.session.get(Application, application_id)
            self.assertEqual(completed.status, 'Completed')
            self.assertEqual(application.interview_access, 'completed')
            self.assertEqual(application.status, 'Under Review')
            self.assertEqual(json.loads(application.status_history)[-1]['status'], 'Under Review')

    def test_application_status_change_sends_candidate_email(self):
        with self.app.app_context():
            recruiter = User.query.filter_by(email='recruiter@example.com').first()
            candidate = User.query.filter_by(email='student@example.com').first()
            job = Job(
                title='Status notification role',
                location='Remote',
                experience='Mid level',
                description='Build and maintain Python services and APIs for our platform.',
                salary='600000',
                user_id=recruiter.id,
            )
            db.session.add(job)
            db.session.flush()
            application = Application(user_id=candidate.id, job_id=job.id, message='')
            db.session.add(application)
            db.session.commit()
            application_id = application.id

        client = self.app.test_client()
        client.post('/sign', data={
            'action': 'signin',
            'email': 'recruiter@example.com',
            'password': 'password123',
        })
        with patch('app.routes._send_feedback_email', return_value=True) as send_email:
            response = client.post(f'/accept_application/{application_id}')

        self.assertEqual(response.status_code, 302)
        send_email.assert_called_once()
        self.assertEqual(send_email.call_args.args[0], 'student@example.com')
        self.assertIn('Offered', send_email.call_args.args[2])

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
