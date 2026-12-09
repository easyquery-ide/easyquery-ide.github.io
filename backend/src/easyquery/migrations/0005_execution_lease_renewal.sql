CREATE FUNCTION easyquery.renew_query_job_lease(
    p_tenant_id uuid,
    p_job_id uuid,
    p_lease_owner text,
    p_lease_generation bigint,
    p_lease_seconds integer
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, easyquery
AS $$
DECLARE
    lease_until timestamptz;
BEGIN
    IF p_tenant_id IS NULL OR p_job_id IS NULL OR p_lease_owner IS NULL
       OR btrim(p_lease_owner) = '' OR p_lease_generation IS NULL
       OR p_lease_generation < 1 OR p_lease_seconds IS NULL
       OR p_lease_seconds NOT BETWEEN 1 AND 3600 THEN
        RAISE EXCEPTION 'invalid query lease renewal request'
            USING ERRCODE = '22023';
    END IF;

    lease_until := now() + make_interval(secs => p_lease_seconds);

    UPDATE easyquery.query_jobs
    SET lease_expires_at = lease_until
    WHERE tenant_id = p_tenant_id
      AND id = p_job_id
      AND lease_owner = p_lease_owner
      AND lease_generation = p_lease_generation
      AND lease_expires_at > now()
      AND status IN ('submitting', 'running', 'cancel_requested')
      AND EXISTS (
          SELECT 1
          FROM easyquery.memberships m
          WHERE m.tenant_id = query_jobs.tenant_id
            AND m.user_id = query_jobs.owner_id
            AND m.active
      );
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    UPDATE easyquery.job_claim_queue
    SET lease_expires_at = lease_until
    WHERE tenant_id = p_tenant_id
      AND job_id = p_job_id
      AND lease_owner = p_lease_owner
      AND lease_generation = p_lease_generation
      AND lease_expires_at > now();
    IF NOT FOUND THEN
        RAISE EXCEPTION 'query job queue lease is missing or changed'
            USING ERRCODE = '40001';
    END IF;

    RETURN true;
END
$$;

REVOKE ALL ON FUNCTION
    easyquery.renew_query_job_lease(uuid, uuid, text, bigint, integer)
    FROM PUBLIC;
