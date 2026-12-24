"""github account: the GitHub account a user connected with "Connect GitHub"

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0008'
down_revision: Union[str, None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('github_login', sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column('github_token', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('github_connected_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('github_connected_at')
        batch_op.drop_column('github_token')
        batch_op.drop_column('github_login')
