CREATE SCHEMA IF NOT EXISTS easyquery;

CREATE TABLE easyquery.organizations (
    id uuid PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE easyquery.memberships (
    tenant_id uuid NOT NULL REFERENCES easyquery.organizations(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('admin', 'member')),
    active boolean NOT NULL DEFAULT true,
    PRIMARY KEY (tenant_id, user_id)
);

CREATE TABLE easyquery.saved_queries (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    name text NOT NULL,
    sql_text text NOT NULL,
    FOREIGN KEY (tenant_id, owner_id)
        REFERENCES easyquery.memberships(tenant_id, user_id)
);

ALTER TABLE easyquery.organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.organizations FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.memberships FORCE ROW LEVEL SECURITY;
ALTER TABLE easyquery.saved_queries ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.saved_queries FORCE ROW LEVEL SECURITY;

CREATE POLICY member_self ON easyquery.memberships
    FOR SELECT USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND user_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND active
    );

CREATE POLICY organization_member ON easyquery.organizations
    FOR SELECT USING (
        id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (SELECT 1 FROM easyquery.memberships m WHERE m.tenant_id = id)
    );

CREATE POLICY private_saved_queries ON easyquery.saved_queries
    USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = saved_queries.tenant_id AND m.user_id = saved_queries.owner_id
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND owner_id = NULLIF(current_setting('easyquery.user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = saved_queries.tenant_id AND m.user_id = saved_queries.owner_id
        )
    );
