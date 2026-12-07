"""The rest of the schema, the four database roles and row-level security.

Tables: `users`, `memberships`, `sessions`, `auth_tokens`, `audit_log`, `usage_counters`,
`exports`, `idempotency_keys`, `lists`, `list_leads` and `org_sources`. The foreign keys to
`users` that 0001 left as plain text are added. Columns that point at `connections` stay plain
text until a later migration creates that table.

Deployment creates the four roles as logins before this runs; a role that is missing (a developer's database)
is created here without a login and reached with `SET ROLE` (`PROSPEKTOR_DATABASE_ROLE`).

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_SOURCES = (
    "'overture','foursquare_os','alltheplaces','brreg','sirene','companies_house',"
    "'site_crawl','google_places','foursquare_api','icypeas','millionverifier','apollo','prospeo'"
)

ACCOUNTS = """
CREATE EXTENSION IF NOT EXISTS citext;

CREATE TABLE users (
    id                  text PRIMARY KEY,
    email               citext NOT NULL UNIQUE,
    name                text NOT NULL DEFAULT '' CHECK (length(name) <= 120),
    password_hash       text NOT NULL,
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    email_verified_at   timestamptz,
    failed_logins       integer NOT NULL DEFAULT 0,
    locked_until        timestamptz,
    last_login_at       timestamptz,
    disabled_at         timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
    org_id     text NOT NULL REFERENCES orgs(id)  ON DELETE CASCADE,
    user_id    text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role       text NOT NULL CHECK (role IN ('owner','admin','member')),
    invited_by text REFERENCES users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, user_id)
);
CREATE INDEX memberships_user ON memberships (user_id);

CREATE TABLE sessions (
    id               text PRIMARY KEY,
    user_id          text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    active_org_id    text REFERENCES orgs(id) ON DELETE SET NULL,
    token_hash       bytea NOT NULL UNIQUE,
    prev_token_hash  bytea UNIQUE,
    prev_valid_until timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    rotated_at       timestamptz NOT NULL DEFAULT now(),
    last_seen_at     timestamptz NOT NULL DEFAULT now(),
    expires_at       timestamptz NOT NULL,
    revoked_at       timestamptz,
    revoked_reason   text,
    ip               inet,
    user_agent       text CHECK (length(user_agent) <= 400)
);
CREATE INDEX sessions_user_active ON sessions (user_id) WHERE revoked_at IS NULL;
CREATE INDEX sessions_expiry ON sessions (expires_at);

CREATE TABLE auth_tokens (
    id         text PRIMARY KEY,
    purpose    text NOT NULL CHECK (purpose IN ('verify_email','reset_password','invite','removal')),
    token_hash bytea NOT NULL UNIQUE,
    user_id    text REFERENCES users(id) ON DELETE CASCADE,
    org_id     text REFERENCES orgs(id)  ON DELETE CASCADE,
    email      citext NOT NULL,
    role       text CHECK (role IN ('owner','admin','member')),
    created_by text REFERENCES users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at    timestamptz
);
CREATE INDEX auth_tokens_pending_invites ON auth_tokens (org_id) WHERE purpose = 'invite' AND used_at IS NULL;

CREATE TABLE audit_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    org_id      text,
    actor_type  text NOT NULL CHECK (actor_type IN ('user','api_key','operator','system')),
    actor_id    text,
    action      text NOT NULL,
    target_type text,
    target_id   text,
    ip          inet,
    user_agent  text,
    request_id  text,
    meta        jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX audit_log_org ON audit_log (org_id, id DESC);
CREATE INDEX audit_log_actor ON audit_log (actor_id, id DESC);

CREATE TABLE usage_counters (
    org_id       text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    day          date NOT NULL,
    metric       text NOT NULL,
    source       text NOT NULL DEFAULT '',
    key_owner    text NOT NULL DEFAULT '' CHECK (key_owner IN ('','platform','customer')),
    api_key_id   text NOT NULL DEFAULT '',
    value        bigint NOT NULL DEFAULT 0,
    est_cost_usd numeric(12, 4) NOT NULL DEFAULT 0,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, day, metric, source, key_owner, api_key_id)
);
"""

SEARCHES = """
CREATE TABLE exports (
    id               text PRIMARY KEY,
    org_id           text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    status           text NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued','running','done','failed','expired')),
    format           text NOT NULL DEFAULT 'csv' CHECK (format IN ('csv','jsonl')),
    selection        jsonb NOT NULL,
    columns          text[],
    exclude_sources  text[] NOT NULL DEFAULT '{}',
    row_count        bigint,
    size_bytes       bigint,
    object_key       text,
    error            text,
    actor_type       text NOT NULL CHECK (actor_type IN ('user','api_key','operator','system')),
    actor_id         text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    expires_at       timestamptz
);
CREATE INDEX exports_org ON exports (org_id, id DESC);
CREATE INDEX exports_expiry ON exports (expires_at) WHERE status = 'done';
CREATE INDEX exports_open ON exports (created_at) WHERE status IN ('queued','running');

CREATE TABLE idempotency_keys (
    org_id         text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    route          text NOT NULL,
    key            text NOT NULL CHECK (length(key) BETWEEN 1 AND 128),
    request_hash   bytea NOT NULL CHECK (octet_length(request_hash) = 32),
    status         text NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress','done')),
    response_code  integer,
    response_body  jsonb,
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, route, key)
);
CREATE INDEX idempotency_keys_age ON idempotency_keys (created_at);
"""

LISTS = f"""
CREATE TABLE lists (
    id                  text PRIMARY KEY,
    org_id              text NOT NULL REFERENCES orgs(id),
    name                text NOT NULL,
    description         text,
    created_by_user_id  text REFERENCES users(id) ON DELETE SET NULL,
    lead_count          integer NOT NULL DEFAULT 0,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    archived_at         timestamptz
);
CREATE UNIQUE INDEX lists_org_name ON lists (org_id, lower(name)) WHERE archived_at IS NULL;

CREATE TABLE list_leads (
    list_id           text NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    lead_id           text COLLATE "C" NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    org_id            text NOT NULL REFERENCES orgs(id),
    added_by_user_id  text REFERENCES users(id) ON DELETE SET NULL,
    added_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (list_id, lead_id)
);
CREATE INDEX list_leads_lead ON list_leads (lead_id);

CREATE TABLE org_sources (
    org_id                   text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    source                   text NOT NULL CHECK (source IN ({_SOURCES})),
    enabled                  boolean NOT NULL,
    connection_id            text,
    settings                 jsonb NOT NULL DEFAULT '{{}}',
    acknowledged_by          text REFERENCES users(id) ON DELETE SET NULL,
    acknowledged_at          timestamptz,
    acknowledgement_version  text,
    acknowledged_ip          inet,
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, source),
    CHECK ((acknowledged_at IS NULL) = (acknowledgement_version IS NULL))
);
CREATE INDEX org_sources_connection ON org_sources (connection_id) WHERE connection_id IS NOT NULL;
"""

# (table, column): the `users` references 0001 created as plain text.
USER_REFERENCES = (
    ("searches", "created_by_user_id"),
    ("suppression_entries", "created_by_user_id"),
    ("api_keys", "created_by"),
    ("api_keys", "revoked_by"),
)

ROLES = ("prospektor_api", "prospektor_worker", "prospektor_crawl", "prospektor_admin")

# Roles belong to the server, not the database, so another database's migration may be creating
# the same role at this moment: losing that race is not an error.
CREATE_MISSING_ROLES = """
DO $$
DECLARE
    wanted text;
BEGIN
    FOREACH wanted IN ARRAY ARRAY['prospektor_api','prospektor_worker','prospektor_crawl','prospektor_admin'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = wanted) THEN
            BEGIN
                EXECUTE format('CREATE ROLE %I NOLOGIN %s', wanted,
                               CASE WHEN wanted = 'prospektor_admin' THEN 'BYPASSRLS' ELSE '' END);
            EXCEPTION WHEN duplicate_object OR unique_violation THEN
                NULL;
            END;
        END IF;
    END LOOP;
END $$;
"""

# `prospektor_admin` owns the tables. Where a superuser ran the migrations
# instead, hand them and the schema over, so the scheduler can create partitions as that role.
OWNED_BY_ADMIN = """
DO $$
DECLARE
    found record;
BEGIN
    IF current_user = 'prospektor_admin' THEN
        RETURN;
    END IF;
    GRANT USAGE, CREATE ON SCHEMA public TO prospektor_admin;
    FOR found IN
        SELECT c.oid::regclass AS name FROM pg_class c
         WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p')
           AND c.relowner <> 'prospektor_admin'::regrole
         ORDER BY c.relkind DESC, c.relname
    LOOP
        EXECUTE format('ALTER TABLE %s OWNER TO prospektor_admin', found.name);
    END LOOP;
END $$;
"""

# Every table with an `org_id` that is not an account table: one policy, no join.
TENANT_TABLES = (
    "searches",
    "search_events",
    "exports",
    "idempotency_keys",
    "org_sources",
    "leads",
    "lead_contacts",
    "lead_sources",
    "lists",
    "list_leads",
    "credit_ledger",
    "usage_counters",
)
_OWN_ORG = "org_id = current_setting('app.org_id', true)"

SEARCH_TASKS_POLICIES = f"""
ALTER TABLE search_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE search_tasks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON search_tasks TO prospektor_api, prospektor_worker
    USING ({_OWN_ORG}) WITH CHECK ({_OWN_ORG});
CREATE POLICY crawl_queue ON search_tasks TO prospektor_crawl
    USING (queue IN ('crawl','browser')) WITH CHECK (queue IN ('crawl','browser'));
"""

# No policy lets a role write a global row (org_id IS NULL), and none allows an update.
SUPPRESSION_POLICIES = f"""
ALTER TABLE suppression_entries ENABLE ROW LEVEL SECURITY;
ALTER TABLE suppression_entries FORCE ROW LEVEL SECURITY;
CREATE POLICY suppression_read ON suppression_entries FOR SELECT
    USING ({_OWN_ORG} OR org_id IS NULL);
CREATE POLICY suppression_insert ON suppression_entries FOR INSERT
    WITH CHECK ({_OWN_ORG});
CREATE POLICY suppression_delete ON suppression_entries FOR DELETE
    USING ({_OWN_ORG});
"""

_DEFINER = "SECURITY DEFINER SET search_path = pg_catalog, public"

FUNCTIONS = f"""
-- The one way a role under row-level security adds a global entry.
CREATE FUNCTION add_global_suppression(p_kind text, p_value_hash bytea, p_token_id text)
RETURNS bigint
LANGUAGE sql {_DEFINER} AS $$
    INSERT INTO suppression_entries (org_id, kind, value_hash, source, source_ref)
    VALUES (NULL, p_kind, p_value_hash, 'removal_request', p_token_id)
    ON CONFLICT (org_id, kind, value_hash) DO UPDATE SET source_ref = suppression_entries.source_ref
    RETURNING id;
$$;

-- The borrow rule's input: crawl tasks queued across all orgs, counted up to
-- p_limit. A role under the tenant policy would count only its own org's.
CREATE FUNCTION queued_crawl_tasks(p_limit integer)
RETURNS integer
LANGUAGE sql STABLE {_DEFINER} AS $$
    SELECT count(*)::integer
      FROM (SELECT 1 FROM search_tasks WHERE queue = 'crawl' AND state = 'queued' LIMIT p_limit) q;
$$;

-- The dispatch-window pump for any (org, queue) windows. The crawl role
-- releases the `merge` its task created, a row of the `search` queue it cannot see. It returns
-- task keys only, and changes nothing but `pending` to `queued`.
CREATE FUNCTION pump_task_windows(p_orgs text[], p_queues text[], p_crawl integer, p_enrich integer,
                                  p_search integer, p_browser integer)
RETURNS TABLE (search_id text, lead_id text, stage text, org_id text, queue text)
LANGUAGE sql {_DEFINER} AS $$
    SELECT pg_advisory_xact_lock(hashtext(w.org_id || ':' || w.queue))
      FROM unnest(p_orgs, p_queues) AS w(org_id, queue);

    WITH room AS (
        SELECT w.org_id, w.queue,
               CASE w.queue WHEN 'crawl' THEN p_crawl WHEN 'enrich' THEN p_enrich
                            WHEN 'search' THEN p_search ELSE p_browser END
               - (SELECT count(*) FROM search_tasks f
                   WHERE f.org_id = w.org_id AND f.queue = w.queue
                     AND f.state IN ('queued','running')) AS n
          FROM unnest(p_orgs, p_queues) AS w(org_id, queue)),
    picked AS (
        SELECT p.search_id, p.lead_id, p.stage
          FROM room r
         CROSS JOIN LATERAL (
               SELECT c.search_id, c.lead_id, c.stage FROM search_tasks c
                WHERE c.org_id = r.org_id AND c.queue = r.queue AND c.state = 'pending'
                ORDER BY c.release_order, c.search_id
                LIMIT greatest(r.n, 0)
                FOR UPDATE SKIP LOCKED) p)
    UPDATE search_tasks t SET state = 'queued', queued_at = now()
      FROM picked p
     WHERE (t.search_id, t.lead_id, t.stage) = (p.search_id, p.lead_id, p.stage)
       AND t.state = 'pending'
    RETURNING t.search_id, t.lead_id, t.stage, t.org_id, t.queue;
$$;

-- The crawl role creates the `merge` or `browser` row that follows a crawl
-- it has finished, and nothing else. Born cancelled when the search is no longer running.
CREATE FUNCTION add_crawl_successor(p_search_id text, p_lead_id text, p_stage text, p_input jsonb,
                                    p_max_attempts integer)
RETURNS TABLE (search_id text, lead_id text, stage text, org_id text, queue text, state text)
LANGUAGE sql {_DEFINER} AS $$
    INSERT INTO search_tasks AS n (search_id, lead_id, stage, org_id, queue, state, max_attempts,
                                   input, finished_at)
    SELECT s.id, p_lead_id, p_stage, s.org_id,
           CASE split_part(p_stage, ':', 1) WHEN 'merge' THEN 'search' ELSE 'browser' END,
           CASE WHEN s.status IN ('queued','running') THEN 'pending' ELSE 'cancelled' END,
           p_max_attempts, coalesce(p_input, '{{}}'),
           CASE WHEN s.status IN ('queued','running') THEN NULL ELSE now() END
      FROM searches s
     WHERE s.id = p_search_id AND p_lead_id <> ''
       AND p_stage IN ('merge','merge:alt','browser','browser:alt')
       AND p_max_attempts BETWEEN 1 AND 10
       AND EXISTS (SELECT 1 FROM search_tasks done
                    WHERE done.search_id = p_search_id AND done.lead_id = p_lead_id
                      AND done.queue IN ('crawl','browser')
                      AND done.state IN ('succeeded','failed'))
    ON CONFLICT DO NOTHING
    RETURNING n.search_id, n.lead_id, n.stage, n.org_id, n.queue, n.state;
$$;
"""

# (signature, roles that may call it)
FUNCTION_GRANTS = (
    ("add_global_suppression(text, bytea, text)", "prospektor_api"),
    ("queued_crawl_tasks(integer)", "prospektor_worker, prospektor_crawl"),
    ("pump_task_windows(text[], text[], integer, integer, integer, integer)", "prospektor_worker, prospektor_crawl"),
    ("add_crawl_successor(text, text, text, jsonb, integer)", "prospektor_crawl"),
)

_APP = "prospektor_api, prospektor_worker"

# Row-level security decides which rows; these decide which statements. The ledger, the audit log
# and events are insert-only for the application roles; retention is the scheduler's, as admin.
GRANTS = f"""
GRANT SELECT, INSERT, UPDATE ON orgs, api_keys TO prospektor_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON users, memberships, sessions, auth_tokens TO prospektor_api;
GRANT SELECT, UPDATE ON orgs TO prospektor_worker;
GRANT SELECT, INSERT ON audit_log, credit_ledger, search_events TO {_APP};
GRANT SELECT, INSERT, DELETE ON suppression_entries TO {_APP};
GRANT SELECT, INSERT, UPDATE, DELETE
   ON searches, search_tasks, leads, lead_contacts, lead_sources, lists, list_leads,
      exports, org_sources, usage_counters
   TO {_APP};
GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys TO prospektor_api;

GRANT SELECT ON site_cache, source_snapshots TO {_APP};
GRANT SELECT, INSERT, UPDATE, DELETE ON geocode_cache TO {_APP};
GRANT SELECT, INSERT, UPDATE, DELETE ON verification_cache, email_finder_cache TO prospektor_worker;
GRANT SELECT ON verification_cache, email_finder_cache TO prospektor_api;

-- The role that parses untrusted HTML: its own task rows (through the queue policy) and the site cache.
GRANT SELECT, UPDATE ON search_tasks TO prospektor_crawl;
GRANT SELECT, INSERT, UPDATE ON site_cache TO prospektor_crawl;
"""

NEW_TABLES_IN_DROP_ORDER = (
    "org_sources",
    "list_leads",
    "lists",
    "idempotency_keys",
    "exports",
    "usage_counters",
    "audit_log",
    "auth_tokens",
    "sessions",
    "memberships",
    "users",
)


def _tenant_policy(table: str) -> str:
    return f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table}
    USING ({_OWN_ORG}) WITH CHECK ({_OWN_ORG});
"""


def upgrade() -> None:
    for ddl in (ACCOUNTS, SEARCHES, LISTS):
        op.execute(ddl)
    for table, column in USER_REFERENCES:
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_{column}_fkey"
            f" FOREIGN KEY ({column}) REFERENCES users(id) ON DELETE SET NULL"
        )

    op.execute(CREATE_MISSING_ROLES)
    op.execute(OWNED_BY_ADMIN)
    for table in TENANT_TABLES:
        op.execute(_tenant_policy(table))
    op.execute(SEARCH_TASKS_POLICIES)
    op.execute(SUPPRESSION_POLICIES)
    op.execute(FUNCTIONS)
    for signature, callers in FUNCTION_GRANTS:
        op.execute(f"ALTER FUNCTION {signature} OWNER TO prospektor_admin")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {callers}")
    op.execute(GRANTS)


def downgrade() -> None:
    """The roles stay: they belong to the server and other databases may use them."""
    for signature, _ in FUNCTION_GRANTS:
        op.execute(f"DROP FUNCTION {signature}")
    for role in ROLES[:3]:
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}")
    for policy in ("suppression_read", "suppression_insert", "suppression_delete"):
        op.execute(f"DROP POLICY {policy} ON suppression_entries")
    op.execute("DROP POLICY crawl_queue ON search_tasks")
    for table in (*TENANT_TABLES, "search_tasks"):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
    for table in (*TENANT_TABLES, "search_tasks", "suppression_entries"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    for table, column in USER_REFERENCES:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {table}_{column}_fkey")
    for table in NEW_TABLES_IN_DROP_ORDER:
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP EXTENSION IF EXISTS citext")
