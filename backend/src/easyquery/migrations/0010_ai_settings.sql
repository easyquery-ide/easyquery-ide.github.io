CREATE TABLE easyquery.ai_settings (
    tenant_id uuid PRIMARY KEY REFERENCES easyquery.organizations(id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE easyquery.ai_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE easyquery.ai_settings FORCE ROW LEVEL SECURITY;

CREATE POLICY ai_settings_read ON easyquery.ai_settings
    FOR SELECT USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (SELECT 1 FROM easyquery.memberships m WHERE m.tenant_id = ai_settings.tenant_id)
    );

CREATE POLICY ai_settings_insert ON easyquery.ai_settings
    FOR INSERT WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = ai_settings.tenant_id AND m.role = 'admin'
        )
    );

CREATE POLICY ai_settings_update ON easyquery.ai_settings
    FOR UPDATE USING (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = ai_settings.tenant_id AND m.role = 'admin'
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(current_setting('easyquery.tenant_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM easyquery.memberships m
            WHERE m.tenant_id = ai_settings.tenant_id AND m.role = 'admin'
        )
    );
