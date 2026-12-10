import argparse
import json
import os
import sys
from datetime import datetime, timedelta

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault('DEMO_MODE', 'true')

from werkzeug.security import generate_password_hash

from app import create_app, db
from app.models import (
    Application,
    DemoActivity,
    DemoNotification,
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


DEMO_PASSWORDS = {
    'admin': 'Admin@SmartRecruit2026!',
    'recruiter': 'Recruiter@SmartRecruit2026!',
    'hiring_manager': 'Manager@SmartRecruit2026!',
    'student1': 'Student1@SmartRecruit2026!',
    'student2': 'Student2@SmartRecruit2026!',
    'student3': 'Student3@SmartRecruit2026!',
}
DEMO_EMAIL_SUFFIX = '@smartrecruit.com'


def demo_name(email):
    return email.split('@', 1)[0].replace('.', ' ').title()


def create_demo_user(email, role, company, first_name, last_name, index, password=None):
    user = User.query.filter_by(email=email).first()
    if user and not getattr(user, 'is_demo', False):
        raise RuntimeError(f'Refusing to overwrite a non-demo account: {email}')
    created = user is None
    if created:
        user = User(email=email)
        db.session.add(user)
    user.first_name = first_name
    user.last_name = last_name
    user.company_name = company
    user.phone_number = f'90000{index:05d}'
    user.birthday = f'{1984 + (index % 16):04d}-{(index % 12) + 1:02d}-{(index % 28) + 1:02d}'
    if created:
        user.password = generate_password_hash(password or DEMO_PASSWORDS.get(role, 'Demo@SmartRecruit2026!'))
    user.role = role
    user.is_active = True
    user.is_demo = True
    user.bio = f'Demo {role.replace("_", " ").title()} profile for the SmartRecruit showcase.'
    if role == 'student':
        user.location = ('Pune', 'Mumbai', 'Bengaluru')[index % 3]
    return user


def seed_users():
    admins = [
        ('admin@smartrecruit.com', 'Aarav', 'Mehta'),
    ]
    recruiters = [
        ('recruiter@smartrecruit.com', 'Priya', 'Nair'),
    ]
    managers = [
        ('manager@smartrecruit.com', 'Aditya', 'Kulkarni'),
    ]
    students = [
        ('student1@smartrecruit.com', 'Arjun', 'Patel'),
        ('student2@smartrecruit.com', 'Meera', 'Singh'),
        ('student3@smartrecruit.com', 'Kabir', 'Verma'),
    ]

    users = {}
    for index, (email, first, last) in enumerate(admins, 1):
        users[email] = create_demo_user(email, 'admin', 'SmartRecruit Demo', first, last, index, DEMO_PASSWORDS['admin'])
    for index, (email, first, last) in enumerate(recruiters, 11):
        users[email] = create_demo_user(email, 'recruiter', 'DemoTech India', first, last, index, DEMO_PASSWORDS['recruiter'])
    for index, (email, first, last) in enumerate(managers, 21):
        users[email] = create_demo_user(email, 'hiring_manager', 'DemoTech India', first, last, index, DEMO_PASSWORDS['hiring_manager'])
    student_password_keys = ('student1', 'student2', 'student3')
    for index, (email, first, last) in enumerate(students, 31):
        users[email] = create_demo_user(email, 'student', 'Student', first, last, index, DEMO_PASSWORDS[student_password_keys[index - 31]])
        users[email].experience_years = 0.5

    first_names = ['Anaya', 'Dhruv', 'Ishita', 'Sai', 'Nisha', 'Harsh', 'Pooja', 'Rahul', 'Tanvi', 'Om',
                   'Riya', 'Aman', 'Sanya', 'Kunal', 'Divya', 'Yash', 'Aditi', 'Nikhil', 'Shreya', 'Varun',
                   'Neel', 'Kriti', 'Abhishek', 'Ira', 'Rohan', 'Mitali', 'Dev', 'Sakshi', 'Arnav', 'Zoya']
    last_names = ['Desai', 'Bose', 'Malhotra', 'Menon', 'Jain', 'Kumar', 'Chauhan', 'Das', 'Roy', 'Pillai',
                  'Sharma', 'Gill', 'Arora', 'Saxena', 'Rao', 'Bhat', 'Mishra', 'Nanda', 'Sen', 'Tripathi',
                  'Ghosh', 'Agarwal', 'Bajaj', 'Khatri', 'Sethi', 'Paul', 'Pandey', 'Suri', 'Chandra', 'Walia']
    skill_sets = [
        'Python, Flask, SQLAlchemy, REST APIs, PostgreSQL',
        'Java, Spring Boot, Hibernate, MySQL, REST',
        'JavaScript, React, Node.js, HTML, CSS',
        'React, TypeScript, HTML, CSS, Accessibility',
        'Python, Django, REST APIs, PostgreSQL, Docker',
        'SQL, Excel, Power BI, Python, Statistics',
        'Python, Machine Learning, pandas, scikit-learn, TensorFlow',
        'Manual Testing, Selenium, Jira, API Testing, Python',
        'Linux, ITIL, Networking, SQL, Incident Management',
        'Linux, Docker, Kubernetes, AWS, CI/CD',
    ]
    locations = ['Pune', 'Mumbai', 'Bengaluru', 'Hyderabad', 'Noida']
    education = [
        'B.Tech Computer Science', 'B.E. Information Technology', 'MCA',
        'B.Sc Computer Science', 'M.Tech Data Science', 'BCA',
    ]
    for i in range(30):
        email = f'demo.candidate{i + 1:02d}@smartrecruit.demo'
        users[email] = create_demo_user(
            email, 'student', 'Student', first_names[i], last_names[i], 100 + i
        )
        user = users[email]
        skills = skill_sets[i % len(skill_sets)]
        user.location = locations[i % len(locations)]
        user.skills = skills
        user.education = education[i % len(education)]
        career_stage = 'Experienced professional' if i >= 12 else 'Recent graduate'
        user.experience_years = 3.5 if i >= 12 else 0.5
        interest = ' and '.join(skills.split(', ')[:2])
        user.bio = (
            f'Demo candidate based in {locations[i % len(locations)]}. '
            f'{career_stage} interested in {interest}.'
        )
        user.cv_file = f'demo_resume_{i + 1:02d}.txt'
    db.session.flush()
    return users


def seed_jobs(recruiters, managers):
    now = datetime.utcnow()
    job_specs = [
        ('Python Developer', 'Pune', 'Mid level', 'Full-time', 'Engineering',
         'Python, Flask, SQLAlchemy, REST, PostgreSQL', 'B.Tech / MCA',
         '6-12 LPA', 'Build and maintain secure Flask APIs, database models, and automated tests.'),
        ('Java Developer', 'Bengaluru', 'Mid level', 'Full-time', 'Engineering',
         'Java, Spring Boot, Hibernate, REST, MySQL', 'B.E. / B.Tech',
         '8-14 LPA', 'Develop enterprise Java services and maintain Spring-based applications.'),
        ('Full Stack Developer', 'Mumbai', 'Senior', 'Full-time', 'Engineering',
         'React, Node.js, JavaScript, SQL, REST', 'B.Tech / MCA',
         '12-18 LPA', 'Create responsive web features and scalable APIs for an Indian SaaS platform.'),
        ('Frontend Developer', 'Hyderabad', 'Junior', 'Full-time', 'Engineering',
         'React, TypeScript, HTML, CSS, Accessibility', 'B.E. / B.Tech',
         '5-9 LPA', 'Deliver accessible, responsive interfaces using React and modern CSS.'),
        ('Backend Developer', 'Noida', 'Mid level', 'Full-time', 'Engineering',
         'Python, Django, REST APIs, PostgreSQL, Docker', 'B.Tech / MCA',
         '7-13 LPA', 'Design backend services, integrations, and high-quality database queries.'),
        ('Data Analyst', 'Pune', 'Entry level', 'Full-time', 'Analytics',
         'SQL, Excel, Power BI, Python, Statistics', 'B.Sc / B.Tech',
         '4-7 LPA', 'Analyze business datasets and publish clear dashboards and reports.'),
        ('Machine Learning Engineer', 'Bengaluru', 'Senior', 'Full-time', 'Data',
         'Python, pandas, scikit-learn, TensorFlow, MLOps', 'M.Tech / M.Sc',
         '15-24 LPA', 'Train, evaluate, and deploy production machine-learning models.'),
        ('Software Tester', 'Hyderabad', 'Mid level', 'Full-time', 'Quality',
         'Selenium, Jira, API Testing, Python, Manual Testing', 'B.Tech / BCA',
         '5-10 LPA', 'Plan test cases and automate regression coverage for web applications.'),
        ('Application Support Engineer', 'Mumbai', 'Entry level', 'Full-time', 'Operations',
         'Linux, ITIL, Networking, SQL, Incident Management', 'B.Sc / BCA',
         '3-6 LPA', 'Provide application support, incident triage, and root-cause documentation.'),
        ('DevOps Engineer', 'Noida', 'Senior', 'Full-time', 'Infrastructure',
         'Linux, Docker, Kubernetes, AWS, CI/CD', 'B.Tech / M.Tech',
         '14-22 LPA', 'Operate cloud infrastructure and improve CI/CD reliability.'),
    ]
    recruiter_list = list(recruiters.values())
    manager_list = list(managers.values())
    jobs = []
    for i, spec in enumerate(job_specs):
        title, location, experience, job_type, role, skills, qualification, salary, summary = spec
        job = Job.query.filter(Job.title == title, Job.is_demo.is_(True)).first()
        if job is None:
            job = Job(title=title)
            db.session.add(job)
        job.location = location
        job.experience = experience
        job.job_type = job_type
        job.job_role = role
        job.description = (
            f'{summary} DEMO record. The role requires {skills} and collaboration with '
            f'product, engineering, and hiring teams.'
        )
        job.salary = salary
        job.date_posted = now - timedelta(days=(i * 3) + 2)
        job.application_deadline = now + timedelta(days=45 - i)
        job.minimum_qualification = qualification
        job.required_skills = skills
        job.number_of_openings = 2 + (i % 4)
        job.user_id = recruiter_list[i % len(recruiter_list)].id
        job.hiring_manager_id = manager_list[i % len(manager_list)].id
        job.is_open = True
        job.is_demo = True
        jobs.append(job)
    db.session.flush()
    return jobs


def seed_applications(candidates, jobs, recruiters):
    status_cycle = [
        'Applied', 'Under Review', 'Shortlisted', 'Interview Scheduled',
        'Interview Completed', 'Selected', 'Rejected',
    ]
    skills_by_job = [
        ('Python, Flask, SQLAlchemy', 'Celery, Redis'),
        ('Java, Spring Boot, SQL', 'Kafka, Cloud'),
        ('React, Node.js, REST', 'GraphQL, Kubernetes'),
        ('React, TypeScript, CSS', 'Angular, Testing'),
        ('Python, Django, PostgreSQL', 'Kafka, Go'),
        ('SQL, Excel, Python', 'Tableau, SAS'),
        ('Python, pandas, TensorFlow', 'Spark, MLOps'),
        ('Selenium, Jira, API Testing', 'Performance Testing'),
        ('Linux, SQL, Networking', 'Kubernetes, Azure'),
        ('Docker, Kubernetes, AWS', 'Terraform, Go'),
    ]
    applications = []
    seen = set()
    i = 0
    while len(applications) < 55:
        candidate = candidates[i % len(candidates)]
        job = jobs[(i * 3 + i // 10) % len(jobs)]
        key = (candidate.id, job.id)
        i += 1
        if key in seen:
            continue
        seen.add(key)
        application = Application.query.filter_by(
            user_id=candidate.id, job_id=job.id
        ).first()
        if application is None:
            application = Application(user_id=candidate.id, job_id=job.id)
            db.session.add(application)
        status = status_cycle[len(applications) % len(status_cycle)]
        score = 55 + ((len(applications) * 7) % 44)
        job_index = jobs.index(job)
        matching, missing = skills_by_job[job_index]
        application.status = status
        application.status_history = json.dumps([
            {'status': 'Applied', 'timestamp': datetime.utcnow().isoformat()},
            {'status': status, 'timestamp': datetime.utcnow().isoformat()},
        ])
        application.ai_score = round(score / 100, 2)
        application.message = str(score)
        application.cover_note = f'DEMO application from {candidate.first_name} {candidate.last_name}.'
        application.submitted_resume = candidate.cv_file
        application.interview_access = 'granted' if 'Interview' in status or status in {'Selected', 'Rejected'} else 'pending'
        application.is_demo = True
        application.screening_status = 'DEMO / SIMULATED'
        application.screening_date = datetime.utcnow() - timedelta(days=(len(applications) % 30))
        application.matching_skills = matching
        application.missing_skills = missing
        application.resume_summary = (
            f'DEMO / SIMULATED summary: {candidate.first_name} has relevant skills '
            f'for {job.title}, based on seeded profile data.'
        )
        application.recruiter_notes = 'DEMO / SIMULATED recruiter review note.'
        applications.append(application)
    db.session.flush()
    return applications


def seed_interviews(applications, recruiters):
    recruiters = list(recruiters.values())
    interviews = []
    for i, application in enumerate(applications[:15]):
        demo_questions = [
            f'DEMO question: Describe a project relevant to the {application.job.title} role.',
            'DEMO question: Explain how you validate quality and collaborate when requirements change.',
        ]
        question_set = None
        if i % 3:
            question_set = InterviewQuestionSet.query.filter_by(
                job_id=application.job_id,
                is_demo=True,
            ).first()
            if question_set is None:
                question_set = InterviewQuestionSet(
                    job_id=application.job_id,
                    questions=json.dumps(demo_questions),
                    config=json.dumps({'source': 'DEMO / SIMULATED'}),
                    is_active=True,
                    is_demo=True,
                )
                db.session.add(question_set)
                db.session.flush()
        existing = Interview.query.filter(
            Interview.application_id == application.id,
            Interview.is_demo.is_(True),
        ).first()
        if existing is None:
            existing = Interview(application_id=application.id)
            db.session.add(existing)
        existing.interviewer_id = application.job.user_id or recruiters[i % len(recruiters)].id
        existing.interview_type = 'AI Interview' if i % 3 else 'Video'
        existing.interview_round = 'Technical' if i % 2 else 'Screening'
        existing.question_set_id = question_set.id if question_set else None
        existing.scheduled_at = datetime.utcnow() + timedelta(days=i + 1)
        existing.duration_minutes = 30 + ((i % 3) * 15)
        existing.meeting_link = f'https://demo.example/interview/{i + 1}'
        existing.interviewer_names = 'Demo Interview Panel'
        existing.questions = json.dumps(demo_questions)
        existing.config = json.dumps({'source': 'DEMO / SIMULATED'})
        existing.notes = 'DEMO / SIMULATED interview. No real candidate or employer is involved.'
        existing.status = 'Completed' if i < 8 else 'Scheduled'
        existing.is_demo = True
        if existing.status == 'Completed':
            existing.started_at = existing.scheduled_at
            existing.completed_at = existing.scheduled_at + timedelta(minutes=existing.duration_minutes)
            existing.responses = json.dumps({
                'q1': 'DEMO answer: I explained my practical experience and implementation approach.',
                'q2': 'DEMO answer: I described testing, monitoring, and collaboration with the team.',
            })
            existing.ai_scores = json.dumps({'technical': 7 + i % 3, 'communication': 7 + (i + 1) % 3})
            existing.overall_score = 7.2 + (i % 4) * 0.5
            existing.evaluation_report = json.dumps({
                'source': 'DEMO / SIMULATED',
                'summary': 'Assistive demonstration evaluation; not produced by a live AI model.',
                'recommendation': 'Review with recruiter',
            })
            existing.recommendation = 'Recommended'
            application.status = 'Interview Completed'
        else:
            application.status = 'Interview Scheduled'
        db.session.flush()
        interviews.append(existing)

        if existing.status == 'Completed':
            feedback = InterviewFeedback.query.filter_by(interview_id=existing.id).first()
            if feedback is None:
                feedback = InterviewFeedback(interview_id=existing.id)
                db.session.add(feedback)
            feedback.technical_skills = 6 + (i % 4)
            feedback.communication = 7 + (i % 3)
            feedback.problem_solving = 7 + (i % 3)
            feedback.overall_rating = 7 + (i % 3)
            feedback.comments = 'DEMO / SIMULATED interview feedback for UI verification.'
            feedback.recommendation = 'Next Round' if i % 2 else 'Selected'
            feedback.is_demo = True
            if application.job.hiring_manager_id is not None:
                manager_review = HiringManagerInterviewReview.query.filter_by(
                    interview_id=existing.id,
                    manager_id=application.job.hiring_manager_id,
                ).first()
                if manager_review is None:
                    manager_review = HiringManagerInterviewReview(
                        interview_id=existing.id,
                        manager_id=application.job.hiring_manager_id,
                    )
                    db.session.add(manager_review)
                manager_review.technical_knowledge = 3 + (i % 3)
                manager_review.problem_solving = 3 + ((i + 1) % 3)
                manager_review.communication = 3 + ((i + 2) % 3)
                manager_review.role_suitability = 3 + (i % 3)
                manager_review.recommendation = 'Next Round' if i % 2 else 'Recommend'
                manager_review.comments = (
                    'DEMO / SIMULATED hiring manager evaluation; verify with a real structured interview.'
                )
                manager_review.is_demo = True
    db.session.flush()
    return interviews


def seed_feedback(candidates, applications, recruiters):
    categories = [
        'Platform Experience', 'Resume Screening', 'AI Interview Experience',
        'Recruiter Communication', 'Job Application Process', 'Technical Issues',
    ]
    tickets = []
    now = datetime.utcnow()
    for i in range(15):
        candidate = candidates[i % len(candidates)]
        application = applications[i % len(applications)]
        subject = f'Demo feedback {i + 1}: {categories[i % len(categories)]}'
        ticket = FeedbackTicket.query.filter(
            FeedbackTicket.subject == subject,
            FeedbackTicket.is_demo.is_(True),
        ).first()
        if ticket is None:
            ticket = FeedbackTicket(subject=subject)
            db.session.add(ticket)
        ticket.ticket_id = f'DEMO-FB-{i + 1:03d}'
        ticket.user_id = candidate.id
        ticket.application_id = application.id
        ticket.assigned_to_id = application.job.user_id
        ticket.category = categories[i % len(categories)]
        ticket.rating = 3 + (i % 3)
        ticket.details = f'DEMO feedback record {i + 1}: the end-to-end recruitment workflow is clear and useful.'
        ticket.status = 'Resolved' if i % 3 == 0 else ('In Progress' if i % 3 == 1 else 'Submitted')
        ticket.is_anonymous = False
        ticket.is_demo = True
        ticket.created_at = now - timedelta(days=i)
        ticket.updated_at = now - timedelta(days=max(i - 2, 0))
        ticket.resolved_at = now - timedelta(days=i - 1) if ticket.status == 'Resolved' else None
        tickets.append(ticket)
    db.session.flush()
    return tickets


def seed_notifications_and_activity(users, jobs, applications, interviews):
    students = [u for u in users.values() if u.role == 'student' and u.is_demo]
    recruiters = [u for u in users.values() if u.role == 'recruiter' and u.is_demo]
    managers = [u for u in users.values() if u.role == 'hiring_manager' and u.is_demo]
    admins = [u for u in users.values() if u.role == 'admin' and u.is_demo]

    notification_specs = [
        ('Application received', 'Your demo application was submitted successfully.', 'application'),
        ('Interview scheduled', 'A DEMO interview schedule is available.', 'interview'),
        ('Candidate shortlisted', 'A candidate was shortlisted in the DEMO pipeline.', 'shortlist'),
        ('Application update', 'The demo application status has changed.', 'status'),
        ('New job posted', 'A new DEMO job is available to candidates.', 'job'),
        ('Profile reminder', 'Complete the remaining demo profile information.', 'profile'),
    ]
    created = 0
    for i, (title, message, kind) in enumerate(notification_specs):
        recipients = students if i < 3 else (recruiters if i == 3 else managers if i == 4 else admins)
        for recipient in recipients[:3]:
            existing = DemoNotification.query.filter_by(
                user_id=recipient.id, title=title, is_demo=True
            ).first()
            if existing is None:
                db.session.add(DemoNotification(
                    user_id=recipient.id,
                    title=title,
                    message=message,
                    notification_type=kind,
                    is_read=(i % 3 == 0),
                    is_demo=True,
                ))
                created += 1

    activity_count = 0
    actor_groups = recruiters + managers + admins
    for i in range(12):
        action = [
            'published a demo job posting',
            'screened a demo candidate',
            'scheduled a demo interview',
            'shortlisted a demo application',
            'updated a demo application status',
            'reviewed demo interview feedback',
        ][i % 6]
        existing = DemoActivity.query.filter_by(
            actor_user_id=actor_groups[i % len(actor_groups)].id,
            action=action,
            is_demo=True,
        ).first()
        if existing is None:
            db.session.add(DemoActivity(
                actor_user_id=actor_groups[i % len(actor_groups)].id,
                action=action,
                entity_type='demo',
                entity_id=(jobs[i % len(jobs)].id if jobs else None),
                is_demo=True,
            ))
            activity_count += 1
    db.session.flush()
    return created, activity_count


def seed_hiring_manager_workspace(managers, jobs, applications):
    task_count = 0
    message_count = 0
    decision_count = 0
    now = datetime.utcnow()
    for index, manager in enumerate(managers.values()):
        assigned_jobs = [job for job in jobs if job.hiring_manager_id == manager.id]
        if not assigned_jobs:
            continue
        job = assigned_jobs[0]
        application = next((item for item in applications if item.job_id == job.id), None)
        if application is None:
            continue

        task_title = f'DEMO: Review {job.title} pipeline'
        if not HiringManagerTask.query.filter_by(
            manager_id=manager.id,
            title=task_title,
            is_demo=True,
        ).first():
            db.session.add(HiringManagerTask(
                manager_id=manager.id,
                job_id=job.id,
                application_id=application.id,
                title=task_title,
                priority='High' if index == 0 else 'Normal',
                due_at=now + timedelta(days=index + 1),
                status='Open',
                is_demo=True,
            ))
            task_count += 1

        body = f'DEMO / SIMULATED: Please share additional role-related context for {application.user.first_name}.'
        if not HiringManagerMessage.query.filter_by(
            application_id=application.id,
            sender_id=manager.id,
            body=body,
            is_demo=True,
        ).first():
            db.session.add(HiringManagerMessage(
                job_id=job.id,
                application_id=application.id,
                sender_id=manager.id,
                recipient_id=job.user_id,
                body=body,
                message_type='request_information',
                status='Pending',
                is_demo=True,
            ))
            message_count += 1

        if not HiringManagerDecision.query.filter_by(
            application_id=application.id,
            manager_id=manager.id,
            action='request_recruiter_review',
            is_demo=True,
        ).first():
            db.session.add(HiringManagerDecision(
                application_id=application.id,
                manager_id=manager.id,
                action='request_recruiter_review',
                previous_status=application.status,
                new_status=application.status,
                reason='DEMO / SIMULATED recommendation history.',
                created_at=now - timedelta(days=index + 1),
                is_demo=True,
            ))
            decision_count += 1
    db.session.flush()
    return task_count, message_count, decision_count


def reset_demo_data():
    HiringManagerDecision.query.filter_by(is_demo=True).delete(synchronize_session=False)
    HiringManagerInterviewReview.query.filter_by(is_demo=True).delete(synchronize_session=False)
    HiringManagerMessage.query.filter_by(is_demo=True).delete(synchronize_session=False)
    HiringManagerTask.query.filter_by(is_demo=True).delete(synchronize_session=False)
    if DemoActivity.query.filter_by(is_demo=True).delete(synchronize_session=False):
        pass
    DemoNotification.query.filter_by(is_demo=True).delete(synchronize_session=False)
    FeedbackTicket.query.filter_by(is_demo=True).delete(synchronize_session=False)
    InterviewFeedback.query.filter_by(is_demo=True).delete(synchronize_session=False)
    Interview.query.filter_by(is_demo=True).delete(synchronize_session=False)
    InterviewQuestionSet.query.filter_by(is_demo=True).delete(synchronize_session=False)
    Application.query.filter_by(is_demo=True).delete(synchronize_session=False)
    SavedJob.query.filter(SavedJob.user_id.in_(db.session.query(User.id).filter(User.is_demo.is_(True)))).delete(synchronize_session=False)
    Job.query.filter_by(is_demo=True).delete(synchronize_session=False)
    User.query.filter_by(is_demo=True).delete(synchronize_session=False)
    db.session.commit()


def seed():
    app = create_app()
    with app.app_context():
        if app.config['APP_ENV'] == 'production':
            raise RuntimeError('Demo data seeding is prohibited in production.')
        if not app.config['DEMO_MODE']:
            raise RuntimeError('Set DEMO_MODE=true in the development environment to seed demo data.')
        try:
            users = seed_users()
            recruiter_map = {u.email: u for u in users.values() if u.role == 'recruiter'}
            manager_map = {u.email: u for u in users.values() if u.role == 'hiring_manager'}
            jobs = seed_jobs(recruiter_map, manager_map)
            candidate_users = [u for u in users.values() if u.role == 'student']
            applications = seed_applications(candidate_users, jobs, recruiter_map)
            interviews = seed_interviews(applications, recruiter_map)
            feedback = seed_feedback(candidate_users, applications, recruiter_map)
            notification_count, activity_count = seed_notifications_and_activity(users, jobs, applications, interviews)
            task_count, message_count, decision_count = seed_hiring_manager_workspace(
                manager_map, jobs, applications
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise

        counts = {
            'users': User.query.filter_by(is_demo=True).count(),
            'candidates': User.query.filter_by(role='student', is_demo=True).count(),
            'jobs': Job.query.filter_by(is_demo=True).count(),
            'applications': Application.query.filter_by(is_demo=True).count(),
            'interviews': Interview.query.filter_by(is_demo=True).count(),
            'interview_feedback': InterviewFeedback.query.filter_by(is_demo=True).count(),
            'interview_question_sets': InterviewQuestionSet.query.filter_by(is_demo=True).count(),
            'feedback': FeedbackTicket.query.filter_by(is_demo=True).count(),
            'notifications': DemoNotification.query.filter_by(is_demo=True).count(),
            'activities': DemoActivity.query.filter_by(is_demo=True).count(),
            'manager_tasks': HiringManagerTask.query.filter_by(is_demo=True).count(),
            'manager_messages': HiringManagerMessage.query.filter_by(is_demo=True).count(),
            'manager_decisions': HiringManagerDecision.query.filter_by(is_demo=True).count(),
            'manager_interview_reviews': HiringManagerInterviewReview.query.filter_by(is_demo=True).count(),
            'manager_tasks_created': task_count,
            'manager_messages_created': message_count,
            'manager_decisions_created': decision_count,
        }
        print('Demo seed complete:', json.dumps(counts, sort_keys=True))
        print('Demo accounts: admin@smartrecruit.com, recruiter@smartrecruit.com, manager@smartrecruit.com, student1@smartrecruit.com, student2@smartrecruit.com, student3@smartrecruit.com')
        return counts


def main():
    parser = argparse.ArgumentParser(description='Seed or reset SmartRecruit demo data.')
    parser.add_argument('--reset', action='store_true', help='Delete explicitly marked demo records only.')
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        if app.config['APP_ENV'] == 'production':
            raise RuntimeError('Demo data operations are prohibited in production.')
        if not app.config['DEMO_MODE']:
            raise RuntimeError('Set DEMO_MODE=true in the development environment.')
        if args.reset:
            answer = input("Type 'DELETE DEMO DATA' to remove demo records only: ").strip()
            if answer != 'DELETE DEMO DATA':
                print('Reset cancelled. No records were changed.')
                return
            try:
                reset_demo_data()
            except Exception:
                db.session.rollback()
                raise
            print('Demo-only records reset successfully.')
            return
    seed()


if __name__ == '__main__':
    main()
