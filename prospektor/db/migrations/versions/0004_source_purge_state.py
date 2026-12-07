"""Where the latest purge of a customer-key source is recorded.

`org_sources.last_purge` holds `{id, status, started_at, finished_at, deleted_values, deleted_leads}`
of the org's most recent purge of that source: what `GET /sources/{name}/purge` reports, and what
refuses a second purge while one runs. Each purge is also a row in `audit_log`.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE org_sources ADD COLUMN last_purge jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE org_sources DROP COLUMN last_purge")
