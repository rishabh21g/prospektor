"""The shared finder cache takes a second platform-key finder, `hunter`.

`email_finder_cache.provider` admitted `icypeas` alone. The list stays one of platform-key finders:
nothing obtained with an organisation's key can be written here.

Revision ID: 0012
Revises: 0009
"""

from alembic import op

revision = "0012"
down_revision = "0009"
branch_labels = None
depends_on = None

# The name Postgres gave the column's inline CHECK in migration 0001.
CONSTRAINT = "email_finder_cache_provider_check"


def _admit(providers: str) -> None:
    op.execute(f"ALTER TABLE email_finder_cache DROP CONSTRAINT {CONSTRAINT}")
    op.execute(f"ALTER TABLE email_finder_cache ADD CONSTRAINT {CONSTRAINT} CHECK (provider IN ({providers}))")


def upgrade() -> None:
    _admit("'icypeas','hunter'")


def downgrade() -> None:
    # A cache: its rows are asked for again, at the provider's price.
    op.execute("DELETE FROM email_finder_cache WHERE provider = 'hunter'")
    _admit("'icypeas'")
