CREATE TABLE easyquery.oidc_login_transactions (
    state_hash bytea PRIMARY KEY CHECK (octet_length(state_hash) = 32),
    issuer text NOT NULL,
    nonce text NOT NULL,
    code_verifier text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);

CREATE INDEX oidc_login_transactions_expiry_idx
    ON easyquery.oidc_login_transactions (expires_at);

CREATE TABLE easyquery.browser_sessions (
    session_hash bytea PRIMARY KEY CHECK (octet_length(session_hash) = 32),
    issuer text NOT NULL,
    subject text NOT NULL,
    user_id uuid NOT NULL,
    external_id text NOT NULL DEFAULT '',
    email text,
    email_verified boolean NOT NULL DEFAULT false,
    name text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);

CREATE INDEX browser_sessions_expiry_idx
    ON easyquery.browser_sessions (expires_at)
    WHERE revoked_at IS NULL;

REVOKE ALL ON easyquery.oidc_login_transactions, easyquery.browser_sessions FROM PUBLIC;
