"""payment request discount

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10 12:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('payment_request', schema=None) as batch_op:
        batch_op.add_column(sa.Column('discount_amount', sa.Float(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('discount_description', sa.String(length=500), nullable=True))


def downgrade():
    with op.batch_alter_table('payment_request', schema=None) as batch_op:
        batch_op.drop_column('discount_description')
        batch_op.drop_column('discount_amount')
