import re
from urllib.parse import quote

import requests
from flask import current_app

from sqlalchemy import text

from . import applications_collection, db
from .storage import check_object_storage, object_storage_configured


_RENDER_API = 'https://api.render.com/v1'
_GITHUB_API = 'https://api.github.com'


def _request_json(url, headers=None, params=None):
    response = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=(2, 4),
    )
    response.raise_for_status()
    return response.json()


def _deployment_entries(response):
    if not isinstance(response, list):
        return []
    return [
        item.get('deploy', item)
        for item in response
        if isinstance(item, dict)
    ]


def _deployment_record(deploy, service_id):
    deploy_id = deploy.get('id')
    return {
        'id': deploy_id or 'unknown',
        'status': deploy.get('status') or 'unknown',
        'created_at': deploy.get('createdAt'),
        'finished_at': deploy.get('finishedAt'),
        'commit': (deploy.get('commit') or {}).get('message') or (deploy.get('commit') or {}).get('id'),
        'dashboard_url': (
            f'https://dashboard.render.com/web/{quote(service_id, safe="")}/deploys/{quote(deploy_id, safe="")}'
            if deploy_id else f'https://dashboard.render.com/web/{quote(service_id, safe="")}'
        ),
    }


def _github_workflow_runs(repository):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        return [], 'GitHub repository is not configured.'
    url = f'{_GITHUB_API}/repos/{repository}/actions/runs'
    try:
        response = _request_json(url, params={'per_page': 5})
    except requests.RequestException as exc:
        current_app.logger.warning('Could not read GitHub Actions status: %s', exc)
        return [], 'GitHub Actions status is currently unavailable.'
    except ValueError:
        current_app.logger.warning('GitHub Actions returned invalid JSON.')
        return [], 'GitHub Actions returned an invalid response.'

    runs = response.get('workflow_runs', []) if isinstance(response, dict) else []
    return [{
        'name': run.get('name') or run.get('display_title') or 'GitHub Actions',
        'status': run.get('status') or 'unknown',
        'conclusion': run.get('conclusion'),
        'created_at': run.get('created_at'),
        'url': run.get('html_url'),
    } for run in runs[:5]], None


def get_deployment_status():
    app = current_app
    service_id = app.config.get('RENDER_SERVICE_ID', '').strip()
    api_key = app.config.get('RENDER_API_KEY', '').strip()
    repository = app.config.get('GITHUB_REPOSITORY', 'Lakshmikant992/SmartRecruit_LLM')
    public_url = (app.config.get('PUBLIC_BASE_URL') or app.config.get('RENDER_EXTERNAL_URL') or '').rstrip('/')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        repository = 'Lakshmikant992/SmartRecruit_LLM'
    if not re.fullmatch(r'https?://[A-Za-z0-9.-]+(?::\d+)?', public_url):
        public_url = ''

    checks = [
        {'name': 'Production secret key', 'configured': bool(app.config.get('SECRET_KEY') and app.config['SECRET_KEY'] != 'local-development-only-change-me'), 'required': True},
        {'name': 'Neon/PostgreSQL URL', 'configured': bool(app.config.get('SQLALCHEMY_DATABASE_URI', '').startswith(('postgresql://', 'postgresql+psycopg://'))), 'required': True},
        {'name': 'MongoDB Atlas connection', 'configured': bool(app.config.get('MONGO_URI')), 'required': True},
        {'name': 'Persistent S3-compatible uploads', 'configured': app.config.get('STORAGE_BACKEND') == 's3' and object_storage_configured(), 'required': True},
        {'name': 'Render read-only monitoring', 'configured': bool(service_id and api_key), 'required': False},
        {'name': 'Production website URL', 'configured': bool(public_url), 'required': False},
        {'name': 'Hugging Face AI token', 'configured': bool(app.config.get('API_TOKEN')), 'required': False},
        {'name': 'SMTP email delivery', 'configured': bool(app.config.get('MAIL_SERVER') and app.config.get('MAIL_USERNAME') and app.config.get('MAIL_PASSWORD')), 'required': False},
    ]

    backend_checks = {'database': 'ok', 'mongodb': 'not_configured', 'object_storage': 'ok'}
    try:
        db.session.execute(text('SELECT 1'))
    except Exception:
        app.logger.exception('Deployment page database check failed.')
        backend_checks['database'] = 'unavailable'
    if app.config.get('MONGO_URI'):
        try:
            if applications_collection is None:
                raise RuntimeError('MongoDB is not connected.')
            applications_collection.database.command('ping')
            backend_checks['mongodb'] = 'ok'
        except Exception:
            app.logger.exception('Deployment page MongoDB check failed.')
            backend_checks['mongodb'] = 'unavailable'
    elif app.config.get('APP_ENV') == 'production':
        backend_checks['mongodb'] = 'not_configured'
    if not check_object_storage():
        backend_checks['object_storage'] = 'unavailable'
    backend_healthy = all(value in {'ok', 'not_configured'} for value in backend_checks.values())
    if app.config.get('APP_ENV') == 'production' and backend_checks['mongodb'] != 'ok':
        backend_healthy = False

    render_service = None
    deploys = []
    render_error = None
    render_dashboard_url = (
        f'https://dashboard.render.com/web/{quote(service_id, safe="")}'
        if service_id else 'https://dashboard.render.com/'
    )
    if service_id and api_key:
        headers = {'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'}
        try:
            service_response = _request_json(f'{_RENDER_API}/services/{quote(service_id, safe="")}', headers=headers)
            render_service = service_response.get('service', service_response) if isinstance(service_response, dict) else None
            deploy_response = _request_json(
                f'{_RENDER_API}/services/{quote(service_id, safe="")}/deploys',
                headers=headers,
                params={'limit': 10},
            )
            deploys = _deployment_entries(deploy_response)
        except requests.RequestException as exc:
            current_app.logger.warning('Could not read Render deployment status: %s', exc)
            render_error = 'Render deployment status is currently unavailable.'
        except ValueError:
            current_app.logger.warning('Render API returned invalid JSON.')
            render_error = 'Render returned an invalid response.'
    elif service_id or api_key:
        render_error = 'Configure both the Render service ID and a read-only API key.'
    else:
        render_error = 'Render API monitoring is not configured.'

    deployments = [_deployment_record(deploy, service_id) for deploy in deploys]
    latest = deployments[0] if deployments else None
    last_successful = next(
        (deploy for deploy in deployments if str(deploy['status']).lower() == 'live'),
        None,
    )
    github_runs, github_error = _github_workflow_runs(repository)
    latest_run = github_runs[0] if github_runs else None
    latest_status = str((latest or {}).get('status', '')).lower()
    workflow_failed = bool(latest_run and latest_run.get('conclusion') == 'failure')
    deployment_failed = latest_status in {'build_failed', 'update_failed', 'pre_deploy_failed'}
    if deployment_failed or workflow_failed:
        failure_notification = (
            'The latest deployment or build check failed. Review the linked logs before deploying again.'
        )
    else:
        failure_notification = None

    if render_service:
        application_status = render_service.get('suspendedAt') and 'suspended' or (
            render_service.get('suspenders') and 'suspended'
        ) or (render_service.get('status') or latest_status or 'unknown')
    elif latest:
        application_status = latest['status']
    else:
        application_status = 'unknown'

    github_url = f'https://github.com/{repository}'
    health_url = f'{public_url}/healthz' if public_url else None
    return {
        'application_status': application_status,
        'backend_status': 'Healthy' if backend_healthy else 'Degraded',
        'backend_healthy': backend_healthy,
        'backend_checks': backend_checks,
        'public_url': public_url or None,
        'health_url': health_url,
        'github_url': github_url,
        'render_dashboard_url': render_dashboard_url,
        'deployment_instructions_url': f'{github_url}/blob/main/README.md#free-tier-deployment',
        'latest_deployment': latest,
        'last_successful_deployment': last_successful,
        'deployments': deployments,
        'render_error': render_error,
        'github_runs': github_runs,
        'github_error': github_error,
        'latest_workflow_run': latest_run,
        'failure_notification': failure_notification,
        'checks': checks,
    }
