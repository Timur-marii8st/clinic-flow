"""Versioned room availability calendars."""
from alembic import op
revision = '0006_schedules'
down_revision = '0005_pilot'
branch_labels = None
depends_on = None

def upgrade():
    op.execute("CREATE TABLE IF NOT EXISTS room_schedules (room_id TEXT PRIMARY KEY REFERENCES rooms(id), version INTEGER NOT NULL, calendar TEXT NOT NULL, updated_at TEXT NOT NULL)")

def downgrade():
    raise RuntimeError('Restore pre-upgrade backup rather than remove availability settings')
