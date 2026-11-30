"""角色关联演员

Revision ID: dfc1a2b3e4d5
Revises: a9d237cc18e1
"""
from alembic import op
import sqlalchemy as sa

revision = "dfc1a2b3e4d5"
down_revision = "a9d237cc18e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("characters") as batch:
        batch.add_column(sa.Column("actor_id", sa.String(length=64), nullable=True,
                                   comment="关联演员 ID：出图时提供面部/身材/气质基准"))
        batch.create_index("ix_characters_actor_id", ["actor_id"])


def downgrade() -> None:
    with op.batch_alter_table("characters") as batch:
        batch.drop_index("ix_characters_actor_id")
        batch.drop_column("actor_id")
