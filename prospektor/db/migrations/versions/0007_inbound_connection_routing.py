"""How an inbound webhook finds the connections of the account it names.

A vendor's webhook names an account (a HubSpot portal), not an org, and two orgs may have connected
the same account. `worker-enrich` runs under row-level security, so it asks one narrow
`SECURITY DEFINER` function, which answers with ids only.

Revision ID: 0007
Revises: 0005
"""

from alembic import op

revision = "0007"
down_revision = "0005"
branch_labels = None
depends_on = None

SIGNATURE = "inbound_connections(text, text)"

FUNCTION = """
CREATE FUNCTION inbound_connections(p_provider text, p_account_id text)
RETURNS TABLE (org_id text, connection_id text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT c.org_id, c.id
      FROM connections c
     WHERE c.provider = p_provider AND c.external_account_id = p_account_id AND c.status = 'active';
$$;
"""


def upgrade() -> None:
    op.execute(FUNCTION)
    op.execute(f"ALTER FUNCTION {SIGNATURE} OWNER TO prospektor_admin")
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO prospektor_worker")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {SIGNATURE}")
