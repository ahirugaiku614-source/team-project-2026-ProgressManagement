-- Add global created_at indexes for the daily message retention scan.
-- This migration does not delete or rewrite message rows.
BEGIN;

CREATE INDEX IF NOT EXISTS ix_chat_messages_created_at_id
    ON chat_messages (created_at, id);

CREATE INDEX IF NOT EXISTS ix_direct_messages_created_at_id
    ON direct_messages (created_at, id);

COMMIT;
