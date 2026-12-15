BEGIN;
ALTER TABLE work_workspace_provisionings
    ADD COLUMN reservation_held BOOLEAN NOT NULL DEFAULT TRUE,
    ADD CONSTRAINT ck_editor_reservation_state CHECK (reservation_held OR state = 'READY');
ALTER TABLE work_editor_availability
    ADD COLUMN release_on_suspend BOOLEAN NOT NULL DEFAULT FALSE;
COMMIT;
