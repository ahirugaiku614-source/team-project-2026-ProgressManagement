BEGIN;
ALTER TABLE teams ADD COLUMN deleting boolean NOT NULL DEFAULT false;
CREATE TABLE team_leave_operations (
    operation_id varchar(36) PRIMARY KEY,
    user_id integer NOT NULL,
    team_id integer NOT NULL,
    confirm_delete boolean NOT NULL,
    successor_id integer,
    deletion_pending boolean NOT NULL,
    checked_at timestamp
);
CREATE INDEX ix_leave_pending ON team_leave_operations(deletion_pending, checked_at);
CREATE TABLE team_cleanup_assets (
    id varchar(36) PRIMARY KEY,
    operation_id varchar(36) NOT NULL REFERENCES team_leave_operations(operation_id),
    kind varchar(16) NOT NULL,
    target varchar(36) NOT NULL,
    state varchar(16) NOT NULL,
    binding json NOT NULL,
    pins json,
    UNIQUE(operation_id, kind, target)
);
COMMIT;
