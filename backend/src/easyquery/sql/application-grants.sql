-- Applied by easyquery-bootstrap-database after packaged migrations.
REVOKE ALL ON ALL TABLES IN SCHEMA easyquery FROM PUBLIC;

GRANT USAGE ON SCHEMA easyquery TO
    easyquery_api, easyquery_worker, easyquery_worker_queue,
    easyquery_provisioner, easyquery_result_maintenance;

GRANT SELECT ON easyquery.organizations, easyquery.memberships TO easyquery_api;
GRANT SELECT, INSERT, DELETE ON
    easyquery.oidc_login_transactions, easyquery.browser_sessions TO easyquery_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.saved_queries TO easyquery_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.saved_query_versions TO easyquery_api;
GRANT SELECT, INSERT, UPDATE ON easyquery.ai_settings TO easyquery_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.connection_profiles TO easyquery_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.connection_grants TO easyquery_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.query_jobs TO easyquery_api;
GRANT SELECT ON easyquery.result_snapshots TO easyquery_api;
GRANT INSERT, DELETE ON easyquery.job_claim_queue TO easyquery_api;
GRANT SELECT ON easyquery.tenant_usage TO easyquery_api;
GRANT INSERT (tenant_id) ON easyquery.tenant_usage TO easyquery_api;
GRANT UPDATE (active_jobs, updated_at) ON easyquery.tenant_usage TO easyquery_api;
GRANT SELECT ON easyquery.tenant_user_limits TO easyquery_api;
GRANT INSERT (tenant_id, user_id) ON easyquery.tenant_user_limits TO easyquery_api;
GRANT UPDATE (window_started_at, request_count) ON easyquery.tenant_user_limits TO easyquery_api;

GRANT SELECT ON easyquery.organizations, easyquery.memberships TO easyquery_worker;
GRANT SELECT ON easyquery.connection_profiles, easyquery.connection_grants TO easyquery_worker;
GRANT SELECT, UPDATE ON easyquery.query_jobs TO easyquery_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON easyquery.result_snapshots TO easyquery_worker;
GRANT SELECT ON easyquery.tenant_usage TO easyquery_worker;
GRANT UPDATE (active_jobs, result_bytes, updated_at) ON easyquery.tenant_usage
    TO easyquery_worker;

GRANT SELECT, UPDATE, DELETE ON easyquery.job_claim_queue TO easyquery_worker_queue;
GRANT EXECUTE ON FUNCTION
    easyquery.fail_revoked_query_job(uuid, uuid, uuid, text, bigint)
    TO easyquery_worker_queue;
GRANT EXECUTE ON FUNCTION
    easyquery.renew_query_job_lease(uuid, uuid, text, bigint, integer)
    TO easyquery_worker;

GRANT EXECUTE ON FUNCTION
    easyquery.provision_member(uuid, text, uuid, text)
    TO easyquery_provisioner;

-- The isolated BYPASSRLS role is used only by the TTL cleanup command.
GRANT SELECT, DELETE ON easyquery.result_snapshots TO easyquery_result_maintenance;
GRANT UPDATE (expires_at) ON easyquery.result_snapshots TO easyquery_result_maintenance;
GRANT SELECT, UPDATE ON easyquery.tenant_usage TO easyquery_result_maintenance;
GRANT UPDATE (result_bytes, updated_at) ON easyquery.tenant_usage
    TO easyquery_result_maintenance;
