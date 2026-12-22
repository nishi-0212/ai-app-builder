"""execution engine: who ran what, where (docker/host), job link, parsed results

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 20:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('executions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('user_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('job_id', sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column('modification_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('backend', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('component', sa.String(length=255), server_default='', nullable=False))
        batch_op.add_column(sa.Column('details', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('started_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index(batch_op.f('ix_executions_user_id'), ['user_id'], unique=False)
        batch_op.create_foreign_key(batch_op.f('fk_executions_user_id_users'), 'users', ['user_id'], ['id'],
                                    ondelete='CASCADE')
        batch_op.create_foreign_key(batch_op.f('fk_executions_modification_id_modifications'), 'modifications',
                                    ['modification_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    with op.batch_alter_table('executions', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('fk_executions_modification_id_modifications'), type_='foreignkey')
        batch_op.drop_constraint(batch_op.f('fk_executions_user_id_users'), type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_executions_user_id'))
        batch_op.drop_column('started_at')
        batch_op.drop_column('details')
        batch_op.drop_column('component')
        batch_op.drop_column('backend')
        batch_op.drop_column('modification_id')
        batch_op.drop_column('job_id')
        batch_op.drop_column('user_id')
