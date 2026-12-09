CREATE FUNCTION easyquery.provision_member(
    p_tenant_id uuid,
    p_organization text,
    p_user_id uuid,
    p_role text
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, easyquery
AS $$
BEGIN
    IF p_tenant_id IS NULL OR p_user_id IS NULL OR p_organization IS NULL
       OR btrim(p_organization) = '' OR p_role IS NULL
       OR p_role NOT IN ('admin', 'member') THEN
        RAISE EXCEPTION 'invalid member provisioning request'
            USING ERRCODE = '22023';
    END IF;

    INSERT INTO easyquery.organizations (id, name)
    VALUES (p_tenant_id, btrim(p_organization))
    ON CONFLICT (id) DO NOTHING;

    INSERT INTO easyquery.memberships (tenant_id, user_id, role)
    VALUES (p_tenant_id, p_user_id, p_role)
    ON CONFLICT (tenant_id, user_id)
    DO UPDATE SET role = EXCLUDED.role, active = true;
END
$$;

REVOKE ALL ON FUNCTION easyquery.provision_member(uuid, text, uuid, text) FROM PUBLIC;
