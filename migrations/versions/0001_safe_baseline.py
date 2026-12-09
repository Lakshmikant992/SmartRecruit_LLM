"""Establish a safe baseline for existing and new databases.

Existing tables and rows are preserved. The application's additive schema
compatibility checks run during app initialization before this revision.
"""

from alembic import op
from sqlalchemy import inspect

from app import db
from app import models  # noqa: F401

revision = '0001_safe_baseline'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    db.metadata.create_all(bind=bind, checkfirst=True)
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    missing_columns = {}

    for table_name, table in db.metadata.tables.items():
        if table_name not in existing_tables:
            continue
        existing_columns = {column['name'] for column in inspector.get_columns(table_name)}
        missing = sorted(column.name for column in table.columns if column.name not in existing_columns)
        if missing:
            missing_columns[table_name] = missing

    if missing_columns:
        details = ', '.join(
            f'{table}: {", ".join(columns)}'
            for table, columns in sorted(missing_columns.items())
        )
        raise RuntimeError(f'Database schema is missing required columns: {details}')


def downgrade():
    raise RuntimeError('The baseline revision cannot be downgraded without risking data loss.')
