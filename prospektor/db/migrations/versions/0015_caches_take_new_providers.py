"""The shared caches take the new platform-key providers.

`email_finder_cache.provider` admits `anymailfinder` beside `icypeas` and `hunter`; the finders whose
answers name people (`findymail`, `prospeo`) are never cached. `verification_cache.provider` admits
`zerobounce` and `neverbounce` beside `millionverifier`.

Revision ID: 0015
Revises: 0014
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

# The names Postgres gave the columns' inline CHECKs in migration 0001.
FINDER_CHECK = "email_finder_cache_provider_check"
VERIFIER_CHECK = "verification_cache_provider_check"


def _admit(table: str, constraint: str, providers: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}")
    op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {constraint} CHECK (provider IN ({providers}))")


def upgrade() -> None:
    _admit("email_finder_cache", FINDER_CHECK, "'icypeas','hunter','anymailfinder'")
    _admit("verification_cache", VERIFIER_CHECK, "'millionverifier','zerobounce','neverbounce'")


def downgrade() -> None:
    # Caches: their rows are asked for again, at the provider's price.
    op.execute("DELETE FROM email_finder_cache WHERE provider = 'anymailfinder'")
    op.execute("DELETE FROM verification_cache WHERE provider IN ('zerobounce','neverbounce')")
    _admit("email_finder_cache", FINDER_CHECK, "'icypeas','hunter'")
    _admit("verification_cache", VERIFIER_CHECK, "'millionverifier'")
