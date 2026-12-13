BEGIN;
CREATE TABLE editor_password_rollouts (
    operation_id VARCHAR(36) PRIMARY KEY,
    slot_id VARCHAR(36) NOT NULL REFERENCES editor_password_slots(id) ON DELETE RESTRICT,
    deployed_version INTEGER NOT NULL CHECK (deployed_version > 0),
    target_version INTEGER NOT NULL CHECK (target_version > deployed_version),
    container_id VARCHAR(64) NOT NULL,
    binding VARCHAR(64) NOT NULL,
    files VARCHAR(64) NOT NULL,
    state VARCHAR(16) NOT NULL,
    envelope BYTEA,
    stopped_at TIMESTAMP,
    UNIQUE(slot_id, target_version),
    CHECK ((state='RESERVED' AND envelope IS NOT NULL) OR (state='APPLIED' AND envelope IS NULL))
);
COMMIT;
