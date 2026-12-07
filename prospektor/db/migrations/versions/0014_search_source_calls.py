"""`search_source_calls`: the requests one search has made to one customer-key source.

The per-search cap of a source that is asked once per lead (`enrich_place`) is held against this
row: the lead tasks of a search run side by side, so a sum of their results would be read too late.
A tenant table under the row-level-security policy every tenant table has; its rows go with their search.

Revision ID: 0014
Revises: 0012
"""

from alembic import op

revision = "0014"
down_revision = "0012"
branch_labels = None
depends_on = None

TABLE = """
CREATE TABLE search_source_calls (
    search_id   text NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    source      text NOT NULL,
    org_id      text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    calls       integer NOT NULL DEFAULT 0 CONSTRAINT search_source_calls_calls_check CHECK (calls >= 0),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (search_id, source)
);
"""

# A migration run by a superuser (a developer's database) leaves the table with it.
OWNED_BY_ADMIN = """
DO $$
BEGIN
    IF current_user <> 'prospektor_admin' THEN
        ALTER TABLE search_source_calls OWNER TO prospektor_admin;
    END IF;
END $$;
"""

_OWN_ORG = "org_id = current_setting('app.org_id', true)"

POLICY = f"""
ALTER TABLE search_source_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE search_source_calls FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON search_source_calls
    USING ({_OWN_ORG}) WITH CHECK ({_OWN_ORG});
"""


def upgrade() -> None:
    op.execute(TABLE)
    op.execute(OWNED_BY_ADMIN)
    op.execute(POLICY)
    # The grants of every tenant table. Only `worker-enrich` writes it today.
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON search_source_calls TO prospektor_api, prospektor_worker")


def downgrade() -> None:
    op.execute("DROP TABLE search_source_calls")
