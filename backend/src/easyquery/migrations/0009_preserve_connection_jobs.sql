ALTER TABLE easyquery.query_jobs
    DROP CONSTRAINT query_jobs_tenant_id_connection_id_fkey,
    ADD CONSTRAINT query_jobs_tenant_id_connection_id_fkey
        FOREIGN KEY (tenant_id, connection_id)
        REFERENCES easyquery.connection_profiles(tenant_id, id) ON DELETE RESTRICT;
