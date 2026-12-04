-- スケジュール管理機能のテーブル拡張・制約・作業基準失効トリガー整合（再実行安全）
BEGIN;

ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS project_id INTEGER REFERENCES projects(id);

ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS start_date DATE;

ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS due_date DATE;

CREATE INDEX IF NOT EXISTS ix_tasks_project_id
    ON tasks(project_id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'ck_tasks_schedule_dates'
          AND conrelid = 'tasks'::regclass
    ) THEN
        ALTER TABLE tasks
            ADD CONSTRAINT ck_tasks_schedule_dates
            CHECK (
                start_date IS NULL
                OR due_date IS NULL
                OR start_date <= due_date
            );
    END IF;
END $$;

DO $$
BEGIN
    -- 008_task_review_api.sql が適用済みの環境では、tasks.project_id 変更時にも
    -- ACTIVE な work_bases を失効させるようトリガー関数を同期する。
    IF to_regclass('work_bases') IS NOT NULL AND to_regprocedure('work_revoke_task_update_fn()') IS NOT NULL THEN
        CREATE OR REPLACE FUNCTION work_revoke_task_update_fn() RETURNS trigger LANGUAGE plpgsql AS $fn$
        BEGIN
            IF (
                OLD.assignee_id IS DISTINCT FROM NEW.assignee_id
                OR OLD.team_id IS DISTINCT FROM NEW.team_id
                OR OLD.project_id IS DISTINCT FROM NEW.project_id
                OR (OLD.status IS DISTINCT FROM NEW.status AND NEW.status = 'DONE')
            ) THEN
                UPDATE work_bases SET state = 'REVOKED' WHERE state = 'ACTIVE' AND task_id = OLD.id;
            END IF;
            RETURN NEW;
        END;
        $fn$;
    END IF;
END $$;

COMMIT;
