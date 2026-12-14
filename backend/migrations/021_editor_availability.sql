BEGIN;
CREATE TABLE work_editor_availability (
    operation_id VARCHAR(36) PRIMARY KEY,
    workspace_id VARCHAR(36) NOT NULL REFERENCES work_workspace_provisionings(workspace_id) ON DELETE CASCADE,
    basis_id VARCHAR(36) NOT NULL,
    generation INTEGER NOT NULL,
    request_id VARCHAR(36) NOT NULL,
    container_id VARCHAR(64) NOT NULL,
    files VARCHAR(64) NOT NULL,
    state VARCHAR(16) NOT NULL,
    CONSTRAINT ck_work_editor_availability_state CHECK (state IN ('SUSPENDING','SUSPENDED','RESUMING','RESUMED'))
);
CREATE INDEX ix_work_editor_availability_workspace ON work_editor_availability(workspace_id, state);
COMMIT;
