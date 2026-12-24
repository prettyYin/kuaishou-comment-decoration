"""Allow removing a source from the picker without deleting its shared media."""
from alembic import op
import sqlalchemy as sa

revision = "df8b29c1a701"
down_revision = "ba088fa93b74"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clip_sources", sa.Column("removed_at", sa.DateTime(), nullable=True))
    op.add_column("clip_locks", sa.Column("opening_unlocked", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("clip_locks", "opening_unlocked")
    op.drop_column("clip_sources", "removed_at")
