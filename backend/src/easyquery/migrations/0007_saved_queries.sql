ALTER TABLE easyquery.saved_queries
    ADD COLUMN description text NOT NULL DEFAULT '',
    ADD COLUMN dialect text NOT NULL DEFAULT 'postgres'
        CHECK (dialect IN ('postgres', 'bigquery')),
    ADD COLUMN connection_id uuid,
    ADD COLUMN tables text[] NOT NULL DEFAULT '{}',
    ADD COLUMN version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now(),
    ADD CONSTRAINT saved_queries_tenant_id_id_owner_id_key UNIQUE (tenant_id, id, owner_id),
    ADD CONSTRAINT saved_queries_connection_fk FOREIGN KEY (tenant_id, connection_id)
        REFERENCES easyquery.connection_profiles (tenant_id, id) ON DELETE SET NULL (connection_id);

CREATE UNIQUE INDEX saved_queries_owner_name
    ON easyquery.saved_queries (tenant_id, owner_id, name);

CREATE TABLE easyquery.saved_query_versions (
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    query_id uuid NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    sql_text text NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (query_id, version),
    FOREIGN KEY (tenant_id, query_id, owner_id)
        REFERENCES easyquery.saved_queries (tenant_id, id, owner_id) ON DELETE CASCADE
);

ALTER TABLE easyquery.saved_queries NO FORCE ROW LEVEL SECURITY;
INSERT INTO easyquery.saved_query_versions (tenant_id, owner_id, query_id, version, sql_text, saved_at)
    SELECT tenant_id, owner_id, id, version, sql_text, created_at
    FROM easyquery.saved_queries;
ALTER TABLE easyquery.saved_queries FORCE ROW LEVEL SECURITY;

ALTER TABLE easyquery.saved_query_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.saved_query_versions FORCE ROW LEVEL SECURITY;
CREATE POLICY private_saved_query_versions ON easyquery.saved_query_versions
    USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = saved_query_versions.tenant_id
              AND m.user_id = saved_query_versions.owner_id
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = saved_query_versions.tenant_id
              AND m.user_id = saved_query_versions.owner_id
        )
    );
