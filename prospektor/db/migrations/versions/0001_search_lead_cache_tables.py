"""The first schema: orgs, keys, ledger, searches, tasks, leads, suppression and the shared caches.

The DDL is written out by hand. Columns that point at `users` or `connections` are plain text here;
the migration that creates those tables adds the foreign keys. Roles, grants and row-level security
come in a later migration.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_CUSTOMER_SOURCES = "('google_places','foursquare_api','apollo','prospeo')"
_KEY_SCOPE = f"CASE WHEN source IN {_CUSTOMER_SOURCES} THEN 'customer' ELSE 'platform' END"

ACCOUNTS = """
CREATE TABLE orgs (
    id              text PRIMARY KEY,
    name            text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
    country         text CHECK (country ~ '^[A-Z]{2}$'),
    settings        jsonb NOT NULL DEFAULT '{}',
    credit_balance  bigint NOT NULL DEFAULT 0,
    credit_reserved bigint NOT NULL DEFAULT 0 CHECK (credit_reserved >= 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    deleted_at      timestamptz,
    CHECK (credit_balance >= 0)
);

CREATE TABLE api_keys (
    id           text PRIMARY KEY,
    org_id       text NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    hash         text NOT NULL UNIQUE,
    hint         text NOT NULL,
    label        text NOT NULL DEFAULT '' CHECK (length(label) <= 120),
    scopes       text[] NOT NULL DEFAULT '{read,write}'
                 CHECK (scopes <@ ARRAY['read','write','enrich']::text[] AND cardinality(scopes) >= 1),
    created_by   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    expires_at   timestamptz,
    revoked_at   timestamptz,
    revoked_by   text
);
CREATE INDEX api_keys_org ON api_keys (org_id);

CREATE TABLE credit_ledger (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id     text NOT NULL REFERENCES orgs(id),
    delta      bigint NOT NULL CHECK (delta <> 0),
    kind       text NOT NULL
               CHECK (kind IN ('grant','reserve','release','settle','charge','refund','adjust')),
    metric     text,
    source     text,
    units      bigint,
    unit_cost  integer,
    search_id  text,
    ref_type   text,
    ref_id     text,
    reason     text NOT NULL DEFAULT '',
    dedupe_key text,
    actor_type text NOT NULL DEFAULT 'system'
               CHECK (actor_type IN ('user','api_key','operator','system')),
    actor_id   text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX credit_ledger_dedupe ON credit_ledger (org_id, dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX credit_ledger_org ON credit_ledger (org_id, id DESC);
CREATE INDEX credit_ledger_search ON credit_ledger (search_id) WHERE search_id IS NOT NULL;
"""

SEARCHES = """
CREATE TABLE searches (
    id                  text PRIMARY KEY,
    org_id              text NOT NULL REFERENCES orgs(id),
    created_by_user_id  text,
    api_key_id          text REFERENCES api_keys(id) ON DELETE SET NULL,
    origin              text NOT NULL
                        CHECK (origin IN ('dashboard','api','cli','mcp','migration')),
    status              text NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued','running','cancelling',
                                          'done','partial','failed','cancelled')),
    stage               text NOT NULL DEFAULT 'queued'
                        CHECK (stage IN ('queued','planning','discovering','processing',
                                         'finalizing','done')),
    params              jsonb NOT NULL,
    category_query      text NOT NULL,
    region_query        text NOT NULL,
    lead_limit          integer CHECK (lead_limit >= 1),
    sources             text[] NOT NULL,
    region_name         text,
    center_lat          double precision,
    center_lng          double precision,
    radius_km           double precision,
    bbox_west           double precision,
    bbox_south          double precision,
    bbox_east           double precision,
    bbox_north          double precision,
    countries           text[],
    categories          text[],
    snapshot_releases   jsonb,
    found_count         integer,
    lead_count          integer NOT NULL DEFAULT 0,
    summary             jsonb,
    event_seq           bigint NOT NULL DEFAULT 0,
    credits_reserved    integer NOT NULL DEFAULT 0,
    credits_claimed     integer NOT NULL DEFAULT 0,
    credits_spent       integer,
    credits_breakdown   jsonb,
    error_code          text,
    error_message       text,
    idempotency_key     text,
    legacy_job_id       text,
    cancel_requested_at timestamptz,
    cancel_keep_results boolean,
    deadline_at         timestamptz,
    last_progress_at    timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    started_at          timestamptz,
    finished_at         timestamptz,
    expires_at          timestamptz
);
CREATE INDEX searches_org_recent ON searches (org_id, created_at DESC);
CREATE INDEX searches_org_status ON searches (org_id, status, created_at DESC);
CREATE INDEX searches_active ON searches (last_progress_at)
    WHERE status IN ('queued','running','cancelling');
CREATE INDEX searches_unsettled ON searches (finished_at)
    WHERE credits_spent IS NULL AND status IN ('done','partial','failed','cancelled');
CREATE INDEX searches_expiry ON searches (expires_at) WHERE expires_at IS NOT NULL;
CREATE UNIQUE INDEX searches_legacy ON searches (legacy_job_id) WHERE legacy_job_id IS NOT NULL;

CREATE TABLE search_events (
    search_id   text NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    seq         bigint NOT NULL,
    org_id      text NOT NULL REFERENCES orgs(id),
    at          timestamptz NOT NULL DEFAULT now(),
    type        text NOT NULL,
    stage       text,
    data        jsonb NOT NULL DEFAULT '{}',
    message     text NOT NULL,
    PRIMARY KEY (search_id, seq)
);

CREATE TABLE search_tasks (
    search_id        text NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    lead_id          text COLLATE "C" NOT NULL DEFAULT '',
    stage            text NOT NULL,
    org_id           text NOT NULL REFERENCES orgs(id),
    queue            text NOT NULL CHECK (queue IN ('search','crawl','browser','enrich')),
    state            text NOT NULL DEFAULT 'pending'
                     CHECK (state IN ('pending','queued','running',
                                      'succeeded','failed','skipped','cancelled')),
    release_order    integer NOT NULL DEFAULT 0,
    attempts         smallint NOT NULL DEFAULT 0,
    max_attempts     smallint NOT NULL DEFAULT 3,
    lease_owner      text,
    lease_expires_at timestamptz,
    not_before       timestamptz,
    input            jsonb NOT NULL DEFAULT '{}',
    result           jsonb,
    error_code       text,
    error_message    text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    queued_at        timestamptz,
    started_at       timestamptz,
    finished_at      timestamptz,
    PRIMARY KEY (search_id, lead_id, stage)
);
CREATE INDEX search_tasks_pending ON search_tasks (org_id, queue, release_order) WHERE state = 'pending';
CREATE INDEX search_tasks_inflight ON search_tasks (org_id, queue) WHERE state IN ('queued','running');
CREATE INDEX search_tasks_open ON search_tasks (search_id) WHERE state IN ('pending','queued','running');
CREATE INDEX search_tasks_leases ON search_tasks (lease_expires_at) WHERE state = 'running';
CREATE INDEX search_tasks_queued ON search_tasks (queue, queued_at) WHERE state = 'queued';
"""

LEADS = f"""
CREATE TABLE leads (
    id                  text COLLATE "C" NOT NULL,
    org_id              text NOT NULL REFERENCES orgs(id),
    search_id           text NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    place_key           text NOT NULL,
    position            integer,
    name                text NOT NULL,
    category            text,
    category_ids        text[] NOT NULL DEFAULT '{{}}',
    chain_key           text,
    legal               jsonb,
    registry_scheme     text CHECK (registry_scheme IN ('no_orgnr','fr_siren','fr_siret','gb_crn')),
    registry_id         text,
    address             text,
    locality            text,
    postcode            text,
    region              text,
    country             text,
    lat                 double precision NOT NULL,
    lng                 double precision NOT NULL,
    website             text,
    domain              text,
    confidence          real NOT NULL DEFAULT 0,
    core_source         text NOT NULL,
    crawl_status        text CHECK (crawl_status IN ('ok','blocked','robots','error')),
    has_website         boolean NOT NULL DEFAULT false,
    has_phone           boolean NOT NULL DEFAULT false,
    has_email           boolean NOT NULL DEFAULT false,
    has_verified_email  boolean NOT NULL DEFAULT false,
    icp_score           smallint CHECK (icp_score BETWEEN 0 AND 100),
    icp_reasons         jsonb,
    icp_signals         jsonb,
    outreach_angle      text,
    outreach_opener     text,
    ai_model            text,
    attributes          jsonb NOT NULL DEFAULT '{{}}',
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id),
    CHECK ((registry_scheme IS NULL) = (registry_id IS NULL))
) PARTITION BY RANGE (id);
CREATE INDEX leads_search_position ON leads (search_id, position);
CREATE INDEX leads_search_score ON leads (search_id, icp_score DESC NULLS LAST);
CREATE INDEX leads_org_recent ON leads (org_id, id DESC);
CREATE INDEX leads_org_domain ON leads (org_id, domain) WHERE domain IS NOT NULL;
CREATE INDEX leads_org_place ON leads (org_id, place_key);
CREATE INDEX leads_org_registry ON leads (org_id, registry_scheme, registry_id) WHERE registry_id IS NOT NULL;
CREATE INDEX leads_customer_core ON leads (org_id, core_source)
    WHERE core_source IN {_CUSTOMER_SOURCES};

CREATE TABLE lead_contacts (
    lead_id             text COLLATE "C" NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    kind                text NOT NULL CHECK (kind IN ('email','phone','website','social')),
    value               text NOT NULL,
    source              text NOT NULL,
    org_id              text NOT NULL REFERENCES orgs(id),
    search_id           text NOT NULL,
    key_scope           text NOT NULL CHECK (key_scope = {_KEY_SCOPE}),
    connection_id       text,
    page_url            text,
    method              text,
    fetched_at          timestamptz NOT NULL,
    source_release      text,
    confirmed_on_site   boolean NOT NULL DEFAULT false,
    unconfirmed         boolean NOT NULL DEFAULT false,
    dead                boolean NOT NULL DEFAULT false,
    domain_mismatch     boolean NOT NULL DEFAULT false,
    shared_across_chain boolean NOT NULL DEFAULT false,
    via_source          text,
    rank                smallint NOT NULL DEFAULT 0,
    email_kind          text CHECK (email_kind IN ('generic','personal','other')),
    mx                  boolean,
    verification        text CHECK (verification IN ('ok','catch_all','invalid','disposable','unknown')),
    verified_at         timestamptz,
    verified_by         text,
    PRIMARY KEY (lead_id, kind, value, source),
    CHECK (key_scope = 'platform' OR connection_id IS NOT NULL)
) PARTITION BY RANGE (lead_id);
CREATE INDEX lead_contacts_search ON lead_contacts (search_id, kind);
CREATE INDEX lead_contacts_customer ON lead_contacts (org_id, source) WHERE key_scope = 'customer';
CREATE INDEX lead_contacts_via ON lead_contacts (org_id, via_source) WHERE via_source IS NOT NULL;

CREATE TABLE lead_sources (
    lead_id           text COLLATE "C" NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    source            text NOT NULL,
    source_record_id  text NOT NULL,
    org_id            text NOT NULL REFERENCES orgs(id),
    search_id         text NOT NULL,
    key_scope         text NOT NULL CHECK (key_scope = {_KEY_SCOPE}),
    connection_id     text,
    source_release    text,
    fetched_at        timestamptz NOT NULL,
    via_source        text,
    match_rule        text,
    match_score       real CHECK (match_score BETWEEN 0 AND 1),
    attributes        jsonb,
    PRIMARY KEY (lead_id, source, source_record_id),
    CHECK (key_scope = 'platform' OR connection_id IS NOT NULL)
) PARTITION BY RANGE (lead_id);
CREATE INDEX lead_sources_customer ON lead_sources (org_id, source) WHERE key_scope = 'customer';
CREATE INDEX lead_sources_via ON lead_sources (org_id, via_source) WHERE via_source IS NOT NULL;
CREATE INDEX lead_sources_record ON lead_sources (source, source_record_id);

-- Catches a lead whose month has no partition yet; it should stay empty.
CREATE TABLE leads_default         PARTITION OF leads         DEFAULT;
CREATE TABLE lead_contacts_default PARTITION OF lead_contacts DEFAULT;
CREATE TABLE lead_sources_default  PARTITION OF lead_sources  DEFAULT;
"""

SUPPRESSION = """
CREATE TABLE suppression_entries (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id              text REFERENCES orgs(id),
    kind                text NOT NULL CHECK (kind IN ('email','domain')),
    value_hash          bytea NOT NULL CHECK (octet_length(value_hash) = 32),
    source              text NOT NULL DEFAULT 'manual'
                        CHECK (source ~ '^(manual|import|lead_action|removal_request|operator|v1_migration|integration:[a-z0-9_]+)$'),
    source_ref          text,
    reason              text CHECK (length(reason) <= 500),
    created_by_user_id  text,
    created_at          timestamptz NOT NULL DEFAULT now(),
    CHECK (org_id IS NOT NULL OR source IN ('removal_request','operator','v1_migration'))
);
CREATE UNIQUE INDEX suppression_unique ON suppression_entries (org_id, kind, value_hash) NULLS NOT DISTINCT;
CREATE INDEX suppression_lookup ON suppression_entries (kind, value_hash);
CREATE INDEX suppression_by_ref ON suppression_entries (org_id, source, source_ref) WHERE source_ref IS NOT NULL;
"""

CACHES = """
CREATE TABLE site_cache (
    url_key            text PRIMARY KEY,
    domain             text NOT NULL,
    source             text NOT NULL DEFAULT 'site_crawl' CHECK (source = 'site_crawl'),
    status             text NOT NULL CHECK (status IN ('ok','blocked','robots','error')),
    error_kind         text,
    block_reason       text,
    http_status        smallint,
    final_url          text,
    tier               text CHECK (tier IN ('http','impersonate','browser')),
    browser_tried      boolean NOT NULL DEFAULT false,
    pages              smallint NOT NULL DEFAULT 0,
    emails             jsonb NOT NULL DEFAULT '[]',
    phones             jsonb NOT NULL DEFAULT '[]',
    structured         jsonb,
    text               text,
    extractor_version  smallint NOT NULL,
    fetched_at         timestamptz NOT NULL,
    expires_at         timestamptz NOT NULL
);
CREATE INDEX site_cache_expiry ON site_cache (expires_at);
CREATE INDEX site_cache_domain ON site_cache (domain);

CREATE TABLE verification_cache (
    email_hash  bytea PRIMARY KEY CHECK (octet_length(email_hash) = 32),
    provider    text NOT NULL CHECK (provider IN ('millionverifier')),
    status      text NOT NULL CHECK (status IN ('ok','catch_all','invalid','disposable')),
    checked_at  timestamptz NOT NULL,
    expires_at  timestamptz NOT NULL
);
CREATE INDEX verification_cache_expiry ON verification_cache (expires_at);

CREATE TABLE email_finder_cache (
    domain      text NOT NULL,
    provider    text NOT NULL CHECK (provider IN ('icypeas')),
    found       boolean NOT NULL,
    emails      jsonb NOT NULL DEFAULT '[]',
    checked_at  timestamptz NOT NULL,
    expires_at  timestamptz NOT NULL,
    PRIMARY KEY (domain, provider)
);
CREATE INDEX email_finder_cache_expiry ON email_finder_cache (expires_at);

CREATE TABLE geocode_cache (
    query_key     text PRIMARY KEY,
    provider      text NOT NULL CHECK (provider IN ('nominatim')),
    found         boolean NOT NULL,
    name          text,
    lat           double precision,
    lng           double precision,
    bbox_west     double precision,
    bbox_south    double precision,
    bbox_east     double precision,
    bbox_north    double precision,
    country_code  text,
    raw           jsonb,
    fetched_at    timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL
);

CREATE TABLE source_snapshots (
    id                     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source                 text NOT NULL CHECK (source IN ('overture','foursquare_os','alltheplaces',
                                                           'brreg','sirene','companies_house')),
    release                text NOT NULL,
    status                 text NOT NULL CHECK (status IN ('ingesting','validating','ready','active',
                                                           'retired','deleted','failed')),
    storage_prefix         text NOT NULL,
    schema_version         smallint NOT NULL,
    row_count              bigint,
    byte_size              bigint,
    file_count             integer,
    stats                  jsonb,
    upstream_published_at  timestamptz,
    ingest_started_at      timestamptz NOT NULL DEFAULT now(),
    ingest_finished_at     timestamptz,
    activated_at           timestamptz,
    retired_at             timestamptz,
    delete_after           timestamptz,
    error                  text,
    UNIQUE (source, release)
);
CREATE UNIQUE INDEX source_snapshots_one_active ON source_snapshots (source) WHERE status = 'active';
"""

# Children before parents. Dropping a partitioned table drops its partitions.
TABLES_IN_DROP_ORDER = (
    "source_snapshots",
    "geocode_cache",
    "email_finder_cache",
    "verification_cache",
    "site_cache",
    "suppression_entries",
    "lead_sources",
    "lead_contacts",
    "leads",
    "search_tasks",
    "search_events",
    "searches",
    "credit_ledger",
    "api_keys",
    "orgs",
)


def upgrade() -> None:
    for ddl in (ACCOUNTS, SEARCHES, LEADS, SUPPRESSION, CACHES):
        op.execute(ddl)


def downgrade() -> None:
    for table in TABLES_IN_DROP_ORDER:
        op.execute(f"DROP TABLE {table}")
