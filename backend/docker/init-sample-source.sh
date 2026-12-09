#!/bin/sh
set -eu

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set ON_ERROR_STOP=1 \
    --set readonly_password="$EASYQUERY_SAMPLE_SOURCE_PASSWORD" <<'SQL'
CREATE ROLE easyquery_readonly LOGIN PASSWORD :'readonly_password';
ALTER ROLE easyquery_readonly SET default_transaction_read_only = on;
CREATE SCHEMA analytics;
CREATE TABLE analytics.sample_sales (
    sale_id integer PRIMARY KEY,
    region text NOT NULL,
    amount numeric(12, 2) NOT NULL,
    sold_at date NOT NULL
);
INSERT INTO analytics.sample_sales (sale_id, region, amount, sold_at) VALUES
    (1, 'north', 125.50, DATE '2026-01-15'),
    (2, 'south', 240.00, DATE '2026-01-16'),
    (3, 'west', 89.99, DATE '2026-01-17');
GRANT CONNECT ON DATABASE easyquery_sample TO easyquery_readonly;
GRANT USAGE ON SCHEMA analytics TO easyquery_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO easyquery_readonly;
SQL
