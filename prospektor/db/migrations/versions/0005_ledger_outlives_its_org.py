"""The credit ledger outlives its organisation.

`org.purge` deletes a soft-deleted organisation's row after 30 days and keeps its `credit_ledger`
rows, with the org id only, as `audit_log` already is. So the ledger's foreign key to `orgs` goes.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE credit_ledger DROP CONSTRAINT credit_ledger_org_id_fkey")


def downgrade() -> None:
    # NOT VALID: ledger rows of organisations purged since the upgrade have no org to point at.
    op.execute(
        "ALTER TABLE credit_ledger ADD CONSTRAINT credit_ledger_org_id_fkey"
        " FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID"
    )
