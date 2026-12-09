"""Add missing foreign keys for manager and interview question-set assignments."""

from alembic import op
from sqlalchemy import inspect, text

revision = '0002_assignment_foreign_keys'
down_revision = '0001_safe_baseline'
branch_labels = None
depends_on = None

FOREIGN_KEYS = (
    ('job', 'fk_job_hiring_manager_id_user', ('hiring_manager_id',), 'user', ('id',)),
    (
        'interview',
        'fk_interview_question_set_id_interview_question_sets',
        ('question_set_id',),
        'interview_question_sets',
        ('id',),
    ),
)


def _foreign_key_exists(table_name, columns, referred_table, referred_columns):
    inspector = inspect(op.get_bind())
    return any(
        tuple(foreign_key.get('constrained_columns') or ()) == columns
        and foreign_key.get('referred_table') == referred_table
        and tuple(foreign_key.get('referred_columns') or ()) == referred_columns
        for foreign_key in inspector.get_foreign_keys(table_name)
    )


def _named_foreign_key_exists(table_name, name):
    return any(
        foreign_key.get('name') == name
        for foreign_key in inspect(op.get_bind()).get_foreign_keys(table_name)
    )


def _check_existing_references():
    bind = op.get_bind()
    orphan_queries = (
        (
            'job.hiring_manager_id',
            'SELECT COUNT(*) FROM job j LEFT JOIN "user" u ON u.id = j.hiring_manager_id '
            'WHERE j.hiring_manager_id IS NOT NULL AND u.id IS NULL',
        ),
        (
            'interview.question_set_id',
            'SELECT COUNT(*) FROM interview i LEFT JOIN interview_question_sets q '
            'ON q.id = i.question_set_id '
            'WHERE i.question_set_id IS NOT NULL AND q.id IS NULL',
        ),
    )
    for relation, query in orphan_queries:
        orphan_count = bind.execute(text(query)).scalar_one()
        if orphan_count:
            raise RuntimeError(
                f'Cannot add the {relation} foreign key: {orphan_count} orphaned rows exist.'
            )


def _create_foreign_key(table_name, name, columns, referred_table, referred_columns):
    if _foreign_key_exists(table_name, columns, referred_table, referred_columns):
        return
    if op.get_bind().dialect.name == 'sqlite':
        with op.batch_alter_table(table_name, recreate='always') as batch:
            batch.create_foreign_key(name, referred_table, list(columns), list(referred_columns))
    else:
        op.create_foreign_key(name, table_name, referred_table, list(columns), list(referred_columns))


def upgrade():
    _check_existing_references()
    for table_name, name, columns, referred_table, referred_columns in FOREIGN_KEYS:
        _create_foreign_key(table_name, name, columns, referred_table, referred_columns)


def downgrade():
    for table_name, name, columns, referred_table, referred_columns in reversed(FOREIGN_KEYS):
        if not _named_foreign_key_exists(table_name, name):
            continue
        if op.get_bind().dialect.name == 'sqlite':
            with op.batch_alter_table(table_name, recreate='always') as batch:
                batch.drop_constraint(name, type_='foreignkey')
        else:
            op.drop_constraint(name, table_name, type_='foreignkey')
