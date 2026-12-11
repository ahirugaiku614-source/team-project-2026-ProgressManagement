-- Apply manually to the reviewed target database. This migration adds only
-- direct-chat tables and does not modify existing application data.
BEGIN;

CREATE TABLE direct_conversations (
    id SERIAL PRIMARY KEY,
    team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE RESTRICT,
    user1_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    user2_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_direct_conversation_members UNIQUE (team_id, user1_id, user2_id),
    CONSTRAINT ck_direct_conversation_user_order CHECK (user1_id < user2_id)
);

CREATE INDEX ix_direct_conversations_team_id ON direct_conversations (team_id);
CREATE INDEX ix_direct_conversations_user1_id ON direct_conversations (user1_id);
CREATE INDEX ix_direct_conversations_user2_id ON direct_conversations (user2_id);

CREATE TABLE direct_messages (
    id SERIAL PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES direct_conversations(id) ON DELETE RESTRICT,
    sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    message TEXT NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_direct_message_content CHECK (
        char_length(message) BETWEEN 1 AND 2000 AND char_length(btrim(message)) > 0
    )
);

CREATE INDEX ix_direct_messages_conversation_created
    ON direct_messages (conversation_id, created_at, id);

COMMIT;
