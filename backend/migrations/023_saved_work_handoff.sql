BEGIN;
-- 既存の準備要求はNULLのまま維持する。ファイル本文は記録しない。
ALTER TABLE work_environment_operations ADD COLUMN handoff_record TEXT;
COMMIT;
