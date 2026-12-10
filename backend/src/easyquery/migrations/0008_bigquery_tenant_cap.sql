ALTER TABLE easyquery.tenant_usage
    ADD COLUMN max_bigquery_bytes bigint CHECK (max_bigquery_bytes > 0);
