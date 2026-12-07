-- 自動作業環境配備レジストリの追加（再実行安全）。
-- 既存データ・作業基準・収集・提出・UNKNOWN記録は変更しない。
BEGIN;

CREATE TABLE IF NOT EXISTS work_workspace_provisionings (
    workspace_id VARCHAR(36) PRIMARY KEY,
    basis_id VARCHAR(36) NOT NULL UNIQUE REFERENCES work_bases(id) ON DELETE RESTRICT,
    member_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    team_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    task_id INTEGER NOT NULL,
    source_generation INTEGER NOT NULL,
    state VARCHAR(24) NOT NULL,
    editor_route_path VARCHAR(128),
    editor_upstream VARCHAR(256),
    collector_endpoint VARCHAR(256),
    container_name VARCHAR(128),
    failure_code VARCHAR(64),
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    ready_at TIMESTAMP,
    retired_at TIMESTAMP,
    CONSTRAINT ck_workspace_provisioning_state
        CHECK (state IN ('PROVISIONING', 'READY', 'FAILED', 'RETIRED')),
    CONSTRAINT ck_workspace_provisioning_generation
        CHECK (source_generation > 0)
);

CREATE INDEX IF NOT EXISTS ix_work_workspace_provisionings_member_state
    ON work_workspace_provisionings(member_id, state);

CREATE INDEX IF NOT EXISTS ix_work_workspace_provisionings_task_state
    ON work_workspace_provisionings(team_id, project_id, task_id, state);

COMMIT;
