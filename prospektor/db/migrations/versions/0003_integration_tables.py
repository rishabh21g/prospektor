"""The five integration tables.

`connections` holds every org-supplied credential, sealed; `sync_runs` and `sync_items`
are the history of a push; `sync_links` is the current link from a business to its record in a
target; `field_mappings` is what is sent where. All five are tenant tables under the one tenant
policy. `org_sources.connection_id`, plain text since 0002, becomes a foreign key.

`sync_items.lead_id` is plain text on purpose: a lead may go with its month's partition while the
history of what was sent stays.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLES = """
CREATE TABLE connections (
    id                    text PRIMARY KEY,
    org_id                text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    provider              text NOT NULL,
    label                 text NOT NULL CHECK (length(label) BETWEEN 1 AND 120),
    auth_kind             text NOT NULL CHECK (auth_kind IN ('oauth2','api_key','webhook_url')),
    status                text NOT NULL DEFAULT 'active'
                          CHECK (status IN ('active','needs_reauth','disconnected')),
    capabilities          text[] NOT NULL DEFAULT '{}',
    external_account_id   text,
    external_account_name text,
    scopes                text[] NOT NULL DEFAULT '{}',
    credentials_enc       bytea,
    credentials_key_id    text,
    credentials_version   integer NOT NULL DEFAULT 1,
    credentials_hint      text,
    access_expires_at     timestamptz,
    settings              jsonb NOT NULL DEFAULT '{}',
    acknowledgement       jsonb,
    last_validated_at     timestamptz,
    last_used_at          timestamptz,
    last_error_code       text,
    last_error_at         timestamptz,
    consecutive_failures  integer NOT NULL DEFAULT 0,
    created_by            text REFERENCES users(id) ON DELETE SET NULL,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    disconnected_at       timestamptz,
    CHECK ((status = 'disconnected') = (credentials_enc IS NULL))
);
CREATE UNIQUE INDEX connections_account_uq ON connections (org_id, provider, external_account_id)
    WHERE status <> 'disconnected';
CREATE INDEX connections_org_idx     ON connections (org_id, provider) WHERE status <> 'disconnected';
CREATE INDEX connections_inbound_idx ON connections (provider, external_account_id) WHERE status = 'active';
CREATE INDEX connections_expiry_idx  ON connections (access_expires_at)
    WHERE status = 'active' AND auth_kind = 'oauth2';

CREATE TABLE sync_runs (
    id               text PRIMARY KEY,
    org_id           text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    connection_id    text NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    kind             text NOT NULL CHECK (kind IN ('push','enrich','pull')),
    trigger          text NOT NULL CHECK (trigger IN ('manual','auto','scheduled','api','retry')),
    status           text NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued','running','paused','succeeded','partial','failed','cancelled')),
    search_id        text REFERENCES searches(id) ON DELETE SET NULL,
    list_id          text REFERENCES lists(id) ON DELETE SET NULL,
    selection        jsonb NOT NULL DEFAULT '{}',
    options          jsonb NOT NULL DEFAULT '{}',
    mapping_snapshot jsonb NOT NULL DEFAULT '[]',
    parent_run_id    text REFERENCES sync_runs(id) ON DELETE SET NULL,
    idempotency_key  text,
    total_items      integer NOT NULL DEFAULT 0,
    created_count    integer NOT NULL DEFAULT 0,
    updated_count    integer NOT NULL DEFAULT 0,
    unchanged_count  integer NOT NULL DEFAULT 0,
    skipped_count    integer NOT NULL DEFAULT 0,
    failed_count     integer NOT NULL DEFAULT 0,
    batches_total    integer NOT NULL DEFAULT 0,
    batches_done     integer NOT NULL DEFAULT 0,
    provider_credits numeric(12, 2) NOT NULL DEFAULT 0,
    error_code       text,
    error_message    text,
    heartbeat_at     timestamptz,
    created_by       text REFERENCES users(id) ON DELETE SET NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    started_at       timestamptz,
    finished_at      timestamptz
);
CREATE UNIQUE INDEX sync_runs_idem_uq ON sync_runs (org_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX sync_runs_org_idx        ON sync_runs (org_id, created_at DESC);
CREATE INDEX sync_runs_connection_idx ON sync_runs (connection_id, created_at DESC);
CREATE INDEX sync_runs_search_idx     ON sync_runs (search_id) WHERE search_id IS NOT NULL;
CREATE INDEX sync_runs_live_idx       ON sync_runs (status, heartbeat_at) WHERE status IN ('queued','running','paused');

CREATE TABLE sync_items (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id           text NOT NULL REFERENCES sync_runs(id) ON DELETE CASCADE,
    org_id           text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    connection_id    text NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    lead_id          text COLLATE "C",
    record_key       text NOT NULL,
    object_kind      text NOT NULL
                     CHECK (object_kind IN ('company','contact','row','association','enrichment','suppression')),
    object_key       text NOT NULL DEFAULT '',
    batch_no         integer NOT NULL DEFAULT 0,
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','sending','created','updated','unchanged','skipped','failed','unknown')),
    attempts         smallint NOT NULL DEFAULT 0,
    payload_hash     bytea,
    external_id      text,
    external_url     text,
    error_code       text,
    error_message    text,
    error_detail     jsonb,
    retryable        boolean,
    provider_credits numeric(8, 2) NOT NULL DEFAULT 0,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sync_items_record_uq UNIQUE (run_id, object_kind, record_key, object_key)
);
CREATE INDEX sync_items_batch_idx  ON sync_items (run_id, batch_no);
CREATE INDEX sync_items_failed_idx ON sync_items (run_id) WHERE status IN ('failed','unknown');
CREATE INDEX sync_items_lead_idx   ON sync_items (org_id, lead_id) WHERE lead_id IS NOT NULL;

CREATE TABLE sync_links (
    connection_id        text NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    org_id               text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    object_kind          text NOT NULL CHECK (object_kind IN ('company','contact','row','enrichment')),
    record_key           text NOT NULL,
    object_key           text NOT NULL DEFAULT '',
    external_id          text,
    external_url         text,
    payload_hash         bytea,
    last_status          text NOT NULL,
    last_error_code      text,
    last_run_id          text REFERENCES sync_runs(id) ON DELETE SET NULL,
    deleted_in_target_at timestamptz,
    created_at           timestamptz NOT NULL DEFAULT now(),
    synced_at            timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (connection_id, object_kind, record_key, object_key)
);
CREATE INDEX sync_links_external_idx ON sync_links (connection_id, object_kind, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX sync_links_org_idx      ON sync_links (org_id, record_key);

CREATE TABLE field_mappings (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id           text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    connection_id    text NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    object_kind      text NOT NULL CHECK (object_kind IN ('company','contact','row')),
    target_field     text NOT NULL,
    target_label     text,
    target_type      text,
    source_field     text,
    constant_value   text,
    transform        text NOT NULL DEFAULT 'none',
    write_policy     text NOT NULL DEFAULT 'always' CHECK (write_policy IN ('always','first_push_only')),
    create_in_target boolean NOT NULL DEFAULT false,
    -- The values of an enum field `prepare()` creates in the target.
    options          text[] NOT NULL DEFAULT '{}',
    enabled          boolean NOT NULL DEFAULT true,
    is_default       boolean NOT NULL DEFAULT true,
    position         integer NOT NULL DEFAULT 0,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((source_field IS NULL) <> (constant_value IS NULL)),
    CONSTRAINT field_mappings_target_uq UNIQUE (connection_id, object_kind, target_field)
);
CREATE INDEX field_mappings_connection_idx ON field_mappings (connection_id, object_kind, position);

ALTER TABLE org_sources ADD CONSTRAINT org_sources_connection_id_fkey
    FOREIGN KEY (connection_id) REFERENCES connections(id) ON DELETE SET NULL;
"""

# Newest first: the order they can be dropped in.
INTEGRATION_TABLES = ("field_mappings", "sync_links", "sync_items", "sync_runs", "connections")
_OWN_ORG = "org_id = current_setting('app.org_id', true)"
_APP = "prospektor_api, prospektor_worker"

# A migration run by a superuser (a developer's database) leaves the tables with it; production
# runs as prospektor_admin, which then owns them already.
OWNED_BY_ADMIN = """
DO $$
DECLARE
    found text;
BEGIN
    IF current_user = 'prospektor_admin' THEN
        RETURN;
    END IF;
    FOREACH found IN ARRAY ARRAY['connections','sync_runs','sync_items','sync_links','field_mappings'] LOOP
        EXECUTE format('ALTER TABLE %I OWNER TO prospektor_admin', found);
    END LOOP;
END $$;
"""


def _tenant_policy(table: str) -> str:
    return f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table}
    USING ({_OWN_ORG}) WITH CHECK ({_OWN_ORG});
"""


def upgrade() -> None:
    op.execute(TABLES)
    op.execute(OWNED_BY_ADMIN)
    for table in INTEGRATION_TABLES:
        op.execute(_tenant_policy(table))
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(INTEGRATION_TABLES)} TO {_APP}")


def downgrade() -> None:
    op.execute("ALTER TABLE org_sources DROP CONSTRAINT org_sources_connection_id_fkey")
    for table in INTEGRATION_TABLES:
        op.execute(f"DROP TABLE {table}")
