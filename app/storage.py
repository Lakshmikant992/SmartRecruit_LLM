import os
from io import BytesIO

from flask import current_app
from werkzeug.utils import secure_filename


_UPLOAD_DIRECTORIES = {
    'cv': 'UPLOAD_FOLDER_CV',
    'photos': 'UPLOAD_FOLDER_PHOTOS',
    'feedback': 'FEEDBACK_UPLOAD_FOLDER',
}


def _upload_key(category, filename):
    if category not in _UPLOAD_DIRECTORIES:
        raise ValueError('Unsupported upload category.')
    safe_name = secure_filename(os.path.basename(filename))
    if not safe_name or safe_name != filename:
        raise ValueError('Invalid upload filename.')
    return f'{category}/{safe_name}'


def _s3_client():
    client = current_app.extensions.get('upload_s3_client')
    if client is None:
        import boto3

        client = boto3.client(
            's3',
            endpoint_url=current_app.config['S3_ENDPOINT_URL'],
            aws_access_key_id=current_app.config['S3_ACCESS_KEY_ID'],
            aws_secret_access_key=current_app.config['S3_SECRET_ACCESS_KEY'],
            region_name=current_app.config['S3_REGION'],
        )
        current_app.extensions['upload_s3_client'] = client
    return client


def object_storage_configured():
    if current_app.config['STORAGE_BACKEND'] != 's3':
        return current_app.config['STORAGE_BACKEND'] == 'local'
    return all(current_app.config.get(key) for key in (
        'S3_ENDPOINT_URL', 'S3_BUCKET', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY',
    ))


def save_upload(category, filename, upload, content_type=None):
    key = _upload_key(category, filename)
    if current_app.config['STORAGE_BACKEND'] == 's3':
        body = upload.stream if hasattr(upload, 'stream') else upload
        if hasattr(body, 'seek'):
            body.seek(0)
        _s3_client().put_object(
            Bucket=current_app.config['S3_BUCKET'],
            Key=key,
            Body=body,
            ContentType=content_type or getattr(upload, 'mimetype', None) or 'application/octet-stream',
        )
        return

    directory = current_app.config[_UPLOAD_DIRECTORIES[category]]
    path = os.path.join(directory, filename)
    os.makedirs(directory, exist_ok=True)
    if hasattr(upload, 'save'):
        upload.save(path)
    else:
        with open(path, 'wb') as destination:
            destination.write(upload)


def read_upload(category, filename):
    key = _upload_key(category, filename)
    if current_app.config['STORAGE_BACKEND'] == 's3':
        from botocore.exceptions import ClientError

        try:
            response = _s3_client().get_object(
                Bucket=current_app.config['S3_BUCKET'],
                Key=key,
            )
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') in {'NoSuchKey', '404', 'NotFound'}:
                return None
            raise
        return response['Body'].read()

    path = os.path.join(current_app.config[_UPLOAD_DIRECTORIES[category]], filename)
    try:
        with open(path, 'rb') as source:
            return source.read()
    except FileNotFoundError:
        return None


def delete_upload(category, filename):
    key = _upload_key(category, filename)
    if current_app.config['STORAGE_BACKEND'] == 's3':
        _s3_client().delete_object(
            Bucket=current_app.config['S3_BUCKET'],
            Key=key,
        )
        return

    path = os.path.join(current_app.config[_UPLOAD_DIRECTORIES[category]], filename)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def check_object_storage():
    if current_app.config['STORAGE_BACKEND'] != 's3':
        return current_app.config['STORAGE_BACKEND'] == 'local'
    if not object_storage_configured():
        return False
    try:
        _s3_client().head_bucket(Bucket=current_app.config['S3_BUCKET'])
        return True
    except Exception:
        current_app.logger.exception('Object storage health check failed.')
        return False


def uploaded_media_url(category, filename):
    if category != 'photos':
        raise ValueError('Only profile photos have public media URLs.')
    return f'/media/photos/{secure_filename(filename)}'


def uploaded_bytes_response(data, filename, mimetype, as_attachment=False):
    from flask import send_file

    return send_file(
        BytesIO(data),
        mimetype=mimetype,
        as_attachment=as_attachment,
        download_name=filename,
    )
