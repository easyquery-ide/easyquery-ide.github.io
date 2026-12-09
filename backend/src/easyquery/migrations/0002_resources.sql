CREATE TABLE easyquery.connection_profiles (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    dialect text NOT NULL CHECK (dialect IN ('postgres', 'bigquery')),
    host text,
    port integer CHECK (port BETWEEN 1 AND 65535),
    username text,
    database_name text,
    options jsonb NOT NULL DEFAULT '{}'::jsonb,
    secret_key_id text,
    secret_wrapped_key bytea,
    secret_ciphertext bytea,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, id, owner_id),
    FOREIGN KEY (tenant_id, owner_id)
        REFERENCES easyquery.memberships(tenant_id, user_id) ON DELETE CASCADE,
    CHECK (
        (secret_key_id IS NULL AND secret_wrapped_key IS NULL AND secret_ciphertext IS NULL)
        OR
        (secret_key_id IS NOT NULL AND secret_wrapped_key IS NOT NULL AND secret_ciphertext IS NOT NULL)
    ),
    CHECK (
        (
            dialect = 'postgres' AND host IS NOT NULL AND port IS NOT NULL
            AND username IS NOT NULL
        )
        OR (
            dialect = 'bigquery' AND host IS NULL AND port IS NULL
            AND username IS NULL AND database_name IS NULL
        )
    )
);

CREATE TABLE easyquery.connection_grants (
    tenant_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    user_id uuid NOT NULL,
    granted_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, connection_id, user_id),
    FOREIGN KEY (tenant_id, connection_id)
        REFERENCES easyquery.connection_profiles(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, connection_id, granted_by)
        REFERENCES easyquery.connection_profiles(tenant_id, id, owner_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, user_id)
        REFERENCES easyquery.memberships(tenant_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, granted_by)
        REFERENCES easyquery.memberships(tenant_id, user_id) ON DELETE CASCADE
);

CREATE TABLE easyquery.tenant_usage (
    tenant_id uuid PRIMARY KEY REFERENCES easyquery.organizations(id) ON DELETE CASCADE,
    active_jobs integer NOT NULL DEFAULT 0 CHECK (active_jobs >= 0),
    max_active_jobs integer NOT NULL DEFAULT 10 CHECK (max_active_jobs BETWEEN 1 AND 1000),
    result_bytes bigint NOT NULL DEFAULT 0 CHECK (result_bytes >= 0),
    max_result_bytes bigint NOT NULL DEFAULT 1073741824 CHECK (max_result_bytes > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE easyquery.tenant_user_limits (
    tenant_id uuid NOT NULL,
    user_id uuid NOT NULL,
    window_started_at timestamptz NOT NULL DEFAULT now(),
    request_count integer NOT NULL DEFAULT 1 CHECK (request_count >= 0),
    PRIMARY KEY (tenant_id, user_id),
    FOREIGN KEY (tenant_id, user_id)
        REFERENCES easyquery.memberships(tenant_id, user_id) ON DELETE CASCADE
);

CREATE TABLE easyquery.query_jobs (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 200),
    sql_text text NOT NULL,
    status text NOT NULL CHECK (
        status IN (
            'queued', 'submitting', 'running', 'cancel_requested', 'succeeded',
            'failed', 'cancelled', 'unknown'
        )
    ),
    state jsonb NOT NULL DEFAULT '{}'::jsonb,
    lease_generation bigint NOT NULL DEFAULT 0 CHECK (lease_generation >= 0),
    lease_owner text,
    lease_expires_at timestamptz,
    cancel_requested boolean NOT NULL DEFAULT false,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, owner_id, idempotency_key),
    UNIQUE (tenant_id, id, owner_id),
    FOREIGN KEY (tenant_id, owner_id)
        REFERENCES easyquery.memberships(tenant_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, connection_id)
        REFERENCES easyquery.connection_profiles(tenant_id, id) ON DELETE CASCADE
);

CREATE INDEX query_jobs_claim_idx
    ON easyquery.query_jobs (status, lease_expires_at, created_at);

CREATE TABLE easyquery.job_claim_queue (
    job_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    lease_owner text,
    lease_generation bigint NOT NULL DEFAULT 0 CHECK (lease_generation >= 0),
    lease_expires_at timestamptz,
    FOREIGN KEY (tenant_id, job_id, owner_id)
        REFERENCES easyquery.query_jobs(tenant_id, id, owner_id) ON DELETE CASCADE
);

CREATE INDEX job_claim_queue_ready_idx
    ON easyquery.job_claim_queue (lease_expires_at, created_at);

CREATE TABLE easyquery.result_snapshots (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    job_id uuid NOT NULL,
    object_key text NOT NULL UNIQUE,
    schema jsonb NOT NULL,
    row_count bigint NOT NULL CHECK (row_count >= 0),
    byte_count bigint NOT NULL CHECK (byte_count >= 0),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, job_id),
    FOREIGN KEY (tenant_id, owner_id)
        REFERENCES easyquery.memberships(tenant_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, job_id, owner_id)
        REFERENCES easyquery.query_jobs(tenant_id, id, owner_id) ON DELETE CASCADE
);

-- The trusted migration owner must have BYPASSRLS; this function is executable only by the queue role.
CREATE FUNCTION easyquery.fail_revoked_query_job(
    p_tenant_id uuid,
    p_job_id uuid,
    p_owner_id uuid,
    p_lease_owner text,
    p_lease_generation bigint
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, easyquery
AS $$
DECLARE
    updated_count integer;
BEGIN
    UPDATE easyquery.query_jobs AS j
    SET status = 'failed',
        error_code = 'membership_revoked',
        lease_generation = p_lease_generation,
        lease_owner = NULL,
        lease_expires_at = NULL,
        updated_at = now()
    WHERE j.tenant_id = p_tenant_id
      AND j.id = p_job_id
      AND j.owner_id = p_owner_id
      AND j.lease_generation <= p_lease_generation
      AND j.status IN ('queued', 'submitting', 'running', 'cancel_requested')
      AND EXISTS (
          SELECT 1 FROM easyquery.job_claim_queue AS q
          WHERE q.tenant_id = p_tenant_id
            AND q.job_id = p_job_id
            AND q.owner_id = p_owner_id
            AND q.lease_owner = p_lease_owner
            AND q.lease_generation = p_lease_generation
      )
      AND NOT EXISTS (
          SELECT 1 FROM easyquery.memberships AS m
          WHERE m.tenant_id = p_tenant_id
            AND m.user_id = p_owner_id
            AND m.active
      );
    GET DIAGNOSTICS updated_count = ROW_COUNT;
    IF updated_count = 0 THEN
        RETURN false;
    END IF;

    UPDATE easyquery.tenant_usage
    SET active_jobs = GREATEST(active_jobs - 1, 0), updated_at = now()
    WHERE tenant_id = p_tenant_id;
    DELETE FROM easyquery.job_claim_queue
    WHERE tenant_id = p_tenant_id
      AND job_id = p_job_id
      AND owner_id = p_owner_id
      AND lease_owner = p_lease_owner
      AND lease_generation = p_lease_generation;
    RETURN true;
END
$$;
REVOKE ALL ON FUNCTION easyquery.fail_revoked_query_job(uuid, uuid, uuid, text, bigint)
    FROM PUBLIC;

ALTER TABLE easyquery.connection_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.connection_profiles FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.connection_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.connection_grants FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.tenant_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.tenant_usage FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.tenant_user_limits ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.tenant_user_limits FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.query_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.query_jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.result_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.result_snapshots FORCE ROW LEVEL SECURITY;

CREATE POLICY memberships_list_self ON easyquery.memberships
    FOR SELECT USING (
        user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid AND active
    );

CREATE POLICY organization_list_self ON easyquery.organizations
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = organizations.id
              AND m.user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
              AND m.active
        )
    );

CREATE POLICY connection_read ON easyquery.connection_profiles
    FOR SELECT USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_profiles.tenant_id
              AND m.user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
              AND m.active
        )
        AND (
            owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
            OR EXISTS (
                SELECT 1 FROM easyquery.connection_grants g
                WHERE g.tenant_id = connection_profiles.tenant_id
                  AND g.connection_id = connection_profiles.id
                  AND g.user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
            )
        )
    );

CREATE POLICY connection_insert ON easyquery.connection_profiles
    FOR INSERT WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_profiles.tenant_id
              AND m.user_id = connection_profiles.owner_id AND m.active
        )
    );

CREATE POLICY connection_owner_modify ON easyquery.connection_profiles
    FOR UPDATE USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_profiles.tenant_id
              AND m.user_id = connection_profiles.owner_id AND m.active
        )
    ) WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_profiles.tenant_id
              AND m.user_id = connection_profiles.owner_id AND m.active
        )
    );

CREATE POLICY connection_owner_delete ON easyquery.connection_profiles
    FOR DELETE USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_profiles.tenant_id
              AND m.user_id = connection_profiles.owner_id AND m.active
        )
    );

CREATE POLICY grant_visible_to_participant ON easyquery.connection_grants
    FOR SELECT USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND (
            user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
            OR granted_by = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        )
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_grants.tenant_id
              AND m.user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
              AND m.active
        )
    );

CREATE POLICY grant_owner_manage ON easyquery.connection_grants
    FOR ALL USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND granted_by = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_grants.tenant_id
              AND m.user_id = connection_grants.granted_by AND m.active
        )
    ) WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND granted_by = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = connection_grants.tenant_id
              AND m.user_id = connection_grants.granted_by AND m.active
        )
    );

CREATE POLICY tenant_usage_member_access ON easyquery.tenant_usage
    USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = tenant_usage.tenant_id
              AND m.user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
              AND m.active
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = tenant_usage.tenant_id
              AND m.user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
              AND m.active
        )
    );

CREATE POLICY tenant_user_limits_private ON easyquery.tenant_user_limits
    USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = tenant_user_limits.tenant_id
              AND m.user_id = tenant_user_limits.user_id AND m.active
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = tenant_user_limits.tenant_id
              AND m.user_id = tenant_user_limits.user_id AND m.active
        )
    );

CREATE POLICY job_private_access ON easyquery.query_jobs
    USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = query_jobs.tenant_id
              AND m.user_id = query_jobs.owner_id AND m.active
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = query_jobs.tenant_id
              AND m.user_id = query_jobs.owner_id AND m.active
        )
    );

CREATE POLICY result_private_access ON easyquery.result_snapshots
    USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = result_snapshots.tenant_id
              AND m.user_id = result_snapshots.owner_id AND m.active
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = result_snapshots.tenant_id
              AND m.user_id = result_snapshots.owner_id AND m.active
        )
    );
