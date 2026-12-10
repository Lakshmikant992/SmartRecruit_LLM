import os
from dotenv import load_dotenv # type: ignore

try:
    import redis
except ImportError:  # pragma: no cover - Redis is optional for local SQLite runs.
    redis = None

load_dotenv()

database_url = os.environ.get('DATABASE_URL', 'sqlite:///site.db')
if database_url.startswith('postgres://'):
    database_url = database_url.replace('postgres://', 'postgresql+psycopg://', 1)
elif database_url.startswith('postgresql://') and '+psycopg' not in database_url:
    database_url = database_url.replace('postgresql://', 'postgresql+psycopg://', 1)
postgresql_configured = database_url.startswith('postgresql+psycopg://')
engine_options = {'pool_pre_ping': True}
if postgresql_configured:
    engine_options.update({
        'pool_recycle': 300,
        'pool_timeout': 10,
        'connect_args': {'connect_timeout': 10},
    })


class Config:
    APP_ENV = os.environ.get('APP_ENV', 'development').lower()
    DEMO_MODE = (
        APP_ENV != 'production'
        and os.environ.get('DEMO_MODE', 'false').lower() == 'true'
    )
    DEMO_ACCOUNTS_ENABLED = os.environ.get('DEMO_ACCOUNTS_ENABLED', 'false').lower() == 'true'
    LOGIN_MAX_ATTEMPTS = int(os.environ.get('LOGIN_MAX_ATTEMPTS', '5'))
    LOGIN_LOCKOUT_SECONDS = int(os.environ.get('LOGIN_LOCKOUT_SECONDS', '900'))
    SECRET_KEY = os.environ.get('SECRET_KEY', 'local-development-only-change-me')
    SQLALCHEMY_DATABASE_URI = database_url
    SQLALCHEMY_ENGINE_OPTIONS = engine_options
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SESSION_TYPE = os.environ.get('SESSION_TYPE', 'secure_cookie')
    SESSION_USE_SIGNER = True
    SESSION_PERMANENT = False
    SESSION_COOKIE_SECURE = APP_ENV == 'production'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_REDIS = redis.from_url(os.environ['REDIS_URL']) if redis and os.environ.get('REDIS_URL') else None
    UPLOAD_FOLDER_CV = os.path.join('app', 'static', 'uploads', 'cv')
    UPLOAD_FOLDER_PHOTOS = os.path.join('app', 'static', 'uploads', 'photos')
    FEEDBACK_UPLOAD_FOLDER = os.environ.get('FEEDBACK_UPLOAD_FOLDER', 'feedback_uploads')
    STORAGE_BACKEND = os.environ.get('STORAGE_BACKEND', 'local').lower()
    S3_ENDPOINT_URL = os.environ.get('S3_ENDPOINT_URL', '')
    S3_BUCKET = os.environ.get('S3_BUCKET', '')
    S3_ACCESS_KEY_ID = os.environ.get('S3_ACCESS_KEY_ID', '')
    S3_SECRET_ACCESS_KEY = os.environ.get('S3_SECRET_ACCESS_KEY', '')
    S3_REGION = os.environ.get('S3_REGION', 'auto')
    FEEDBACK_MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
    FEEDBACK_AI_SENTIMENT_ENABLED = os.environ.get('FEEDBACK_AI_SENTIMENT_ENABLED', 'false').lower() == 'true'
    API_TOKEN = os.environ.get('API_TOKEN', '')
    API_URL = os.environ.get(
        'API_URL',
        'https://api-inference.huggingface.co/models/meta-llama/Meta-Llama-3-8B-Instruct',
    )
    MONGO_URI = os.environ.get('MONGO_URI', '')
    MONGO_DB_NAME = os.environ.get('MONGO_DB_NAME', 'applications')
    MAIL_SERVER = os.environ.get('MAIL_SERVER', '')
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'true').lower() == 'true'
    MAIL_USE_SSL = os.environ.get('MAIL_USE_SSL', 'false').lower() == 'true'
    MAIL_PORT = int(os.environ.get('MAIL_PORT', '465' if MAIL_USE_SSL else '587'))
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_DEFAULT_SENDER = os.environ.get(
        'MAIL_DEFAULT_SENDER',
        os.environ.get('MAIL_FROM', 'no-reply@example.com'),
    )
    MAIL_FROM = os.environ.get('MAIL_FROM', MAIL_DEFAULT_SENDER)
    ENABLE_INTERVIEW_REMINDERS = os.environ.get('ENABLE_INTERVIEW_REMINDERS', 'true').lower() == 'true'
    CORS_ORIGINS = [origin.strip() for origin in os.environ.get('CORS_ORIGINS', '').split(',') if origin.strip()]
    MAX_CONTENT_LENGTH = int(os.environ.get('MAX_CONTENT_LENGTH', 16 * 1024 * 1024))
    PUBLIC_BASE_URL = os.environ.get('PUBLIC_BASE_URL', '').rstrip('/')
    RENDER_EXTERNAL_URL = os.environ.get('RENDER_EXTERNAL_URL', '').rstrip('/')
    GITHUB_REPOSITORY = os.environ.get('GITHUB_REPOSITORY', 'Lakshmikant992/SmartRecruit_LLM')
    RENDER_API_KEY = os.environ.get('RENDER_API_KEY', '')
    RENDER_SERVICE_ID = os.environ.get('RENDER_SERVICE_ID', '')
