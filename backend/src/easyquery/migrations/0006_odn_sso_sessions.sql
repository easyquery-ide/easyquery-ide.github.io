ALTER TABLE easyquery.browser_sessions
    ADD COLUMN odn_ticket text,
    ADD COLUMN odn_verifier text,
    ADD CONSTRAINT odn_session_credentials_pair
        CHECK ((odn_ticket IS NULL) = (odn_verifier IS NULL));
