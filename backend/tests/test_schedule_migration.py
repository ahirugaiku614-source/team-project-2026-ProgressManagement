"""承認済み隔離PostgreSQL専用: 001～013マイグレーション連鎖と013の再実行安全性を検証する。"""

import os
from pathlib import Path
import unittest
from uuid import uuid4


@unittest.skipUnless(
    os.environ.get("STAGE10_SYNTHETIC_POSTGRES") == "approved"
    and os.environ.get("PROJECT_TEST_DATABASE_URL"),
    "Requires approved isolated synthetic PostgreSQL",
)
class ScheduleMigrationTests(unittest.TestCase):
    """013前スキーマからの移行、013再実行、およびDBトリガーの project_id 失効を検証する。"""

    def setUp(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.engine import make_url

        url = make_url(os.environ["PROJECT_TEST_DATABASE_URL"])
        self.assertEqual(url.get_backend_name(), "postgresql")
        self.assertTrue((url.database or "").startswith("stage10_synthetic_"))
        self.engine = create_engine(url, pool_size=2)
        self.addCleanup(self.engine.dispose)
        self.schema = "sched_mig_" + uuid4().hex
        self.text = text

        with self.engine.begin() as db:
            db.execute(text("CREATE SCHEMA " + self.schema))
        self.addCleanup(self.drop_own_schema)

        scripts = [
            p for p in sorted((Path(__file__).parents[1] / "migrations").glob("*.sql"))
            if int(p.name[:3]) <= 13
        ]
        self.assertEqual([int(p.name[:3]) for p in scripts], list(range(1, 14)))
        self.scripts = scripts

        # 001～013適用前の最小ベーススキーマを構築（tasks に project_id / start_date / due_date はまだ無い）
        raw = self.engine.raw_connection()
        try:
            with raw.cursor() as cursor:
                cursor.execute("SET search_path TO " + self.schema)
                cursor.execute("SET lock_timeout TO '3s'")
                cursor.execute("SET statement_timeout TO '8s'")
                cursor.execute(
                    """
                    CREATE TABLE users (
                        id SERIAL PRIMARY KEY,
                        firebase_uid VARCHAR(128) UNIQUE NOT NULL,
                        email VARCHAR(255),
                        name VARCHAR(100),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE teams (
                        id SERIAL PRIMARY KEY,
                        name VARCHAR(100) NOT NULL,
                        invite_code VARCHAR(20) UNIQUE NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE team_members (
                        id SERIAL PRIMARY KEY,
                        team_id INTEGER NOT NULL REFERENCES teams(id),
                        user_id INTEGER NOT NULL REFERENCES users(id),
                        role VARCHAR(50) DEFAULT 'member',
                        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE projects (
                        id SERIAL PRIMARY KEY,
                        name VARCHAR(100) NOT NULL,
                        description TEXT,
                        team_id INTEGER NOT NULL REFERENCES teams(id),
                        created_by INTEGER NOT NULL REFERENCES users(id),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE tasks (
                        id SERIAL PRIMARY KEY,
                        title VARCHAR(200) NOT NULL,
                        description TEXT,
                        status VARCHAR(20) DEFAULT 'TODO',
                        user_id INTEGER REFERENCES users(id),
                        team_id INTEGER REFERENCES teams(id),
                        assignee_id INTEGER REFERENCES users(id),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE project_tasks (
                        id SERIAL PRIMARY KEY,
                        title VARCHAR(200) NOT NULL,
                        description TEXT,
                        status VARCHAR(20) DEFAULT 'TODO',
                        progress INTEGER DEFAULT 0,
                        start_date TIMESTAMP,
                        end_date TIMESTAMP,
                        project_id INTEGER NOT NULL REFERENCES projects(id),
                        assignee_id INTEGER REFERENCES users(id),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE task_comments (
                        id SERIAL PRIMARY KEY,
                        task_id INTEGER NOT NULL REFERENCES tasks(id),
                        user_id INTEGER NOT NULL REFERENCES users(id),
                        content TEXT NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE attachments (
                        id SERIAL PRIMARY KEY,
                        task_id INTEGER NOT NULL REFERENCES tasks(id),
                        file_name VARCHAR(255) NOT NULL,
                        file_path VARCHAR(500) NOT NULL,
                        uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    INSERT INTO users(id, firebase_uid, email, name)
                    VALUES (1, 'sched-owner', 'owner@example.invalid', 'Owner'),
                           (2, 'sched-member', 'member@example.invalid', 'Member');
                    INSERT INTO teams(id, name, invite_code)
                    VALUES (1, 'Sched Team', 'sched-code');
                    INSERT INTO team_members(team_id, user_id, role)
                    VALUES (1, 1, 'owner'), (1, 2, 'member');
                    INSERT INTO projects(id, name, team_id, created_by)
                    VALUES (1, 'Project 1', 1, 1), (2, 'Project 2', 1, 1);
                    INSERT INTO tasks(id, title, user_id, team_id, assignee_id)
                    VALUES (100, 'Legacy Task', 1, 1, 2);
                    SELECT setval(pg_get_serial_sequence('tasks', 'id'), 100);
                    """
                )
                raw.commit()
                for script in self.scripts:
                    cursor.execute(script.read_text(encoding="utf-8"))
                    raw.commit()
                # 013 は2回連続で実行しても安全（冪等）であることを確認
                cursor.execute(self.scripts[-1].read_text(encoding="utf-8"))
                raw.commit()
        finally:
            raw.close()

    def drop_own_schema(self):
        self.assertRegex(self.schema, r"^sched_mig_[0-9a-f]{32}$")
        with self.engine.begin() as db:
            db.execute(self.text("DROP SCHEMA " + self.schema + " CASCADE"))

    def test_013_schema_preserves_rows_enforces_dates_and_revokes_on_project_change(self):
        from sqlalchemy import inspect
        from sqlalchemy.exc import IntegrityError

        inspector = inspect(self.engine)
        cols = {c["name"] for c in inspector.get_columns("tasks", schema=self.schema)}
        self.assertTrue({"project_id", "start_date", "due_date"}.issubset(cols))
        indexes = {i["name"] for i in inspector.get_indexes("tasks", schema=self.schema)}
        self.assertIn("ix_tasks_project_id", indexes)

        with self.engine.begin() as db:
            db.execute(self.text("SET LOCAL search_path TO " + self.schema))
            legacy = db.execute(
                self.text("SELECT id, title, project_id, start_date, due_date FROM tasks WHERE id = 100")
            ).mappings().one()
            self.assertEqual(legacy["title"], "Legacy Task")
            self.assertIsNone(legacy["project_id"])
            self.assertIsNone(legacy["start_date"])
            self.assertIsNone(legacy["due_date"])

            # start_date <= due_date は許可
            db.execute(
                self.text(
                    "UPDATE tasks SET project_id = 1, start_date = DATE '2026-12-01', due_date = DATE '2026-12-10' WHERE id = 100"
                )
            )

        # start_date > due_date は CHECK 制約で拒否
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as db:
                db.execute(self.text("SET LOCAL search_path TO " + self.schema))
                db.execute(
                    self.text(
                        "UPDATE tasks SET start_date = DATE '2026-12-20', due_date = DATE '2026-12-10' WHERE id = 100"
                    )
                )

        # work_revoke_task_update_fn() が project_id 変更で ACTIVE work_bases を失効させることを検証
        with self.engine.begin() as db:
            db.execute(self.text("SET LOCAL search_path TO " + self.schema))
            basis_id = str(uuid4())
            ws_id = str(uuid4())
            db.execute(
                self.text(
                    """
                    INSERT INTO work_bases(
                        id, member_id, team_id, project_id, task_id, workspace_id,
                        source_generation, folder_path, binding_version, base_commit,
                        policy_version, created_at, state
                    ) VALUES (
                        :id, 2, 1, 1, 100, :ws_id, 1, 'assignments/task-1',
                        :bv, :bc, 1, CURRENT_TIMESTAMP, 'ACTIVE'
                    )
                    """
                ),
                {"id": basis_id, "ws_id": ws_id, "bv": "a" * 64, "bc": "b" * 40},
            )
            db.execute(self.text("UPDATE tasks SET project_id = 2 WHERE id = 100"))
            state = db.execute(
                self.text("SELECT state FROM work_bases WHERE id = :id"),
                {"id": basis_id},
            ).scalar_one()
            self.assertEqual(state, "REVOKED")


if __name__ == "__main__":
    unittest.main()
