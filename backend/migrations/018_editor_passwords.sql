BEGIN;
CREATE TABLE editor_password_accounts (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version > 0),
    verifier BYTEA NOT NULL
);
CREATE TABLE editor_password_slots (
    id VARCHAR(36) PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES editor_password_accounts(user_id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version > 0),
    state VARCHAR(16) NOT NULL,
    ciphertext BYTEA,
    workspace_id VARCHAR(36),
    generation INTEGER,
    request_id VARCHAR(36),
    UNIQUE(user_id, request_id),
    UNIQUE(workspace_id, generation),
    CHECK ((state = 'AVAILABLE' AND ciphertext IS NOT NULL AND workspace_id IS NULL
            AND generation IS NULL AND request_id IS NULL)
        OR (state IN ('ASSIGNED', 'APPLIED', 'PENDING_RESET') AND workspace_id IS NOT NULL
            AND generation IS NOT NULL AND generation > 0 AND request_id IS NOT NULL
            AND ((state IN ('ASSIGNED', 'APPLIED') AND ciphertext IS NOT NULL)
                 OR (state = 'PENDING_RESET' AND ciphertext IS NULL))))
);
CREATE INDEX ix_editor_password_pool ON editor_password_slots(user_id, version, state);
COMMIT;
