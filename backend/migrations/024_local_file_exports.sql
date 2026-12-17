BEGIN;
-- 作業基準に紐づく取得証跡のみ。既存行は変更しない。
CREATE TABLE local_file_exports (
    id VARCHAR(36) PRIMARY KEY,
    basis_id VARCHAR(36) NOT NULL REFERENCES work_bases(id) ON DELETE CASCADE,
    binding VARCHAR(64) NOT NULL,
    head VARCHAR(40) NOT NULL,
    manifest TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL
);
CREATE INDEX ix_local_file_exports_basis_id ON local_file_exports (basis_id);
COMMIT;
