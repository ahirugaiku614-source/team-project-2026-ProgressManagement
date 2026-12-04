BEGIN;

ALTER TABLE tasks
ADD COLUMN IF NOT EXISTS project_id INTEGER
REFERENCES projects(id);

ALTER TABLE tasks
ADD COLUMN IF NOT EXISTS start_date DATE;

ALTER TABLE tasks
ADD COLUMN IF NOT EXISTS due_date DATE;

ALTER TABLE tasks
ADD CONSTRAINT ck_tasks_schedule_dates
CHECK (
    start_date IS NULL
    OR due_date IS NULL
    OR start_date <= due_date
);

CREATE INDEX IF NOT EXISTS ix_tasks_project_id
ON tasks(project_id);

COMMIT;
