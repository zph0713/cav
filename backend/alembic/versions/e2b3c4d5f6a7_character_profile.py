"""角色档案字段

Revision ID: e2b3c4d5f6a7
Revises: dfc1a2b3e4d5
"""
from alembic import op
import sqlalchemy as sa

revision = "e2b3c4d5f6a7"
down_revision = "dfc1a2b3e4d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("characters") as batch:
        batch.add_column(sa.Column("profile", sa.JSON(), nullable=True,
                                   server_default="{}", comment="角色档案：关系/性格/职业/内心倾向/兴趣/背景"))


def downgrade() -> None:
    with op.batch_alter_table("characters") as batch:
        batch.drop_column("profile")
