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


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'local-development-only-change-me')
    SQLALCHEMY_DATABASE_URI = database_url
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SESSION_TYPE = os.environ.get('SESSION_TYPE', 'secure_cookie')
    SESSION_USE_SIGNER = True
    SESSION_PERMANENT = False
    SESSION_REDIS = redis.from_url(os.environ['REDIS_URL']) if redis and os.environ.get('REDIS_URL') else None
    UPLOAD_FOLDER_CV = os.path.join('app', 'static', 'uploads', 'cv')
    UPLOAD_FOLDER_PHOTOS = os.path.join('app', 'static', 'uploads', 'photos')
    FEEDBACK_UPLOAD_FOLDER = os.environ.get('FEEDBACK_UPLOAD_FOLDER', 'feedback_uploads')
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
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 587))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'true').lower() == 'true'
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_FROM = os.environ.get('MAIL_FROM', 'no-reply@example.com')
    ENABLE_INTERVIEW_REMINDERS = os.environ.get('ENABLE_INTERVIEW_REMINDERS', 'true').lower() == 'true'
    CORS_ORIGINS = [origin.strip() for origin in os.environ.get('CORS_ORIGINS', '').split(',') if origin.strip()]
    MAX_CONTENT_LENGTH = int(os.environ.get('MAX_CONTENT_LENGTH', 16 * 1024 * 1024))
