"""Share links: a secret address to one search's or one list's results.

`share_links` is a tenant table under the same row-level security policy as the others. The public page knows
only the secret, so `api` finds the link through one narrow `SECURITY DEFINER` function, which
answers for a link that is live and whose org is not deleted, and with that row alone.

Revision ID: 0009
Revises: 0007
"""

from alembic import op

revision = "0009"
down_revision = "0007"
branch_labels = None
depends_on = None

TABLE = """
CREATE TABLE share_links (
    id                  text PRIMARY KEY,
    org_id              text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    search_id           text REFERENCES searches(id) ON DELETE CASCADE,
    list_id             text REFERENCES lists(id) ON DELETE CASCADE,
    title               text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
    token_hash          bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    created_by_user_id  text REFERENCES users(id) ON DELETE SET NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL,
    revoked_at          timestamptz,
    CHECK (num_nonnulls(search_id, list_id) = 1),
    -- No link without an end, and none longer than 30 days.
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 days')
);
CREATE INDEX share_links_org_live ON share_links (org_id, id DESC) WHERE revoked_at IS NULL;
CREATE INDEX share_links_search   ON share_links (search_id) WHERE search_id IS NOT NULL;
CREATE INDEX share_links_list     ON share_links (list_id) WHERE list_id IS NOT NULL;
"""

# A migration run by a superuser (a developer's database) leaves the table with it.
OWNED_BY_ADMIN = """
DO $$
BEGIN
    IF current_user <> 'prospektor_admin' THEN
        ALTER TABLE share_links OWNER TO prospektor_admin;
    END IF;
END $$;
"""

_OWN_ORG = "org_id = current_setting('app.org_id', true)"

POLICY = f"""
ALTER TABLE share_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE share_links FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON share_links
    USING ({_OWN_ORG}) WITH CHECK ({_OWN_ORG});
"""

SIGNATURE = "share_link_by_token(bytea)"

FUNCTION = """
CREATE FUNCTION share_link_by_token(p_token_hash bytea)
RETURNS TABLE (id text, org_id text, search_id text, list_id text, title text, expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT l.id, l.org_id, l.search_id, l.list_id, l.title, l.expires_at
      FROM share_links l
      JOIN orgs o ON o.id = l.org_id
     WHERE l.token_hash = p_token_hash
       AND l.revoked_at IS NULL AND l.expires_at > now() AND o.deleted_at IS NULL;
$$;
"""


def upgrade() -> None:
    op.execute(TABLE)
    op.execute(OWNED_BY_ADMIN)
    op.execute(POLICY)
    # A link is revoked, never deleted, by the application; rows go with their search, list or org.
    op.execute("GRANT SELECT, INSERT, UPDATE ON share_links TO prospektor_api")
    # Like every tenant table, readable by the worker under the policy; nothing there writes it.
    op.execute("GRANT SELECT ON share_links TO prospektor_worker")
    op.execute(FUNCTION)
    op.execute(f"ALTER FUNCTION {SIGNATURE} OWNER TO prospektor_admin")
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO prospektor_api")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {SIGNATURE}")
    op.execute("DROP TABLE share_links")
