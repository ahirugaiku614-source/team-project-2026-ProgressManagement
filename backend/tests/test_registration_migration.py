"""012登録マイグレーションのPostgreSQL専用テスト。"""

import os
import unittest
import uuid
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from psycopg2 import Error


@unittest.skipUnless(
    os.environ.get("PROJECT_TEST_DATABASE_URL"),
    "Requires temporary PostgreSQL",
)
class RegistrationMigrationTests(unittest.TestCase):

    def setUp(self):
        url = make_url(
            os.environ["PROJECT_TEST_DATABASE_URL"]
        )

        # 通常の開発用DBへの誤接続を防止
        if (
            url.get_backend_name() != "postgresql"
            or url.database != "pr23_fresh_db"
        ):
            self.fail(
                "Use the dedicated pr23_fresh_db database"
            )

        self.schema = (
            "registration_test_" + uuid.uuid4().hex
        )

        self.engine = create_engine(url)

        with self.engine.begin() as conn:
            conn.execute(
                text(f'CREATE SCHEMA "{self.schema}"')
            )

        self.engine.dispose()
        self.addCleanup(self.cleanup_schema)

        @event.listens_for(self.engine, "connect")
        def set_search_path(connection, record):
            with connection.cursor() as cursor:
                cursor.execute(
                    f'SET search_path TO "{self.schema}"'
                )
            connection.commit()

        self.create_legacy_tables()

    def cleanup_schema(self):
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text(
                        f'DROP SCHEMA IF EXISTS '
                        f'"{self.schema}" CASCADE'
                    )
                )
        finally:
            self.engine.dispose()

    def create_legacy_tables(self):
        statements = [
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                firebase_uid VARCHAR NOT NULL UNIQUE,
                email VARCHAR NOT NULL
            )
            """,
            """
            CREATE TABLE teams (
                id INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                description TEXT,
                invite_code VARCHAR NOT NULL UNIQUE
            )
            """,
            """
            CREATE TABLE projects (
                id INTEGER PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                description TEXT,
                team_id INTEGER NOT NULL
                    REFERENCES teams(id),
                created_by INTEGER NOT NULL
                    REFERENCES users(id)
            )
            """,
            """
            INSERT INTO users VALUES
                (1, 'user1', 'user1@example.com'),
                (2, 'user2', 'user2@example.com')
            """,
            """
            INSERT INTO teams VALUES
                (1, 'Team A', 'Keep A', 'invite-a'),
                (2, 'Team B', 'Keep B', 'invite-b')
            """,
            """
            INSERT INTO projects VALUES
                (1, 'Project A', 'Keep A', 1, 1),
                (2, 'Project B', 'Keep B', 1, 2),
                (3, 'Project C', 'Keep C', 2, 2)
            """,
        ]

        with self.engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement))

    def migrate(self):
        path = (
            Path(__file__).parents[1]
            / "migrations"
            / "012_registration_idempotency.sql"
        )

        script = path.read_text(encoding="utf-8")

        connection = self.engine.raw_connection()

        try:
            with connection.cursor() as cursor:
                cursor.execute(script)

            connection.commit()

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()

    def old_rows(self):
        queries = {
            "users": """
                SELECT id, firebase_uid, email
                FROM users ORDER BY id
            """,
            "teams": """
                SELECT id, name, description, invite_code
                FROM teams ORDER BY id
            """,
            "projects": """
                SELECT id, name, description,
                       team_id, created_by
                FROM projects ORDER BY id
            """,
        }

        with self.engine.connect() as conn:
            return {
                name: [
                    dict(row)
                    for row in conn.execute(
                        text(query)
                    ).mappings()
                ]
                for name, query in queries.items()
            }

    def execute(self, statement, params=None):
        with self.engine.begin() as conn:
            conn.execute(
                text(statement),
                params or {},
            )

    def insert_team(self, identifier, creator, key):
        self.execute(
            """
            INSERT INTO teams (
                id, name, invite_code,
                created_by, request_key
            )
            VALUES (
                :id, :name, :invite,
                :creator, :key
            )
            """,
            {
                "id": identifier,
                "name": f"Team {identifier}",
                "invite": f"invite-{identifier}",
                "creator": creator,
                "key": key,
            },
        )

    def insert_project(
        self, identifier, team, creator, key
    ):
        self.execute(
            """
            INSERT INTO projects (
                id, name, team_id,
                created_by, request_key
            )
            VALUES (
                :id, :name, :team,
                :creator, :key
            )
            """,
            {
                "id": identifier,
                "name": f"Project {identifier}",
                "team": team,
                "creator": creator,
                "key": key,
            },
        )

    # 1. 旧DBへの適用と既存データの保持
    def test_migration_preserves_existing_data(self):
        before = self.old_rows()

        self.migrate()

        self.assertEqual(self.old_rows(), before)

        schema = inspect(self.engine)

        teams = {
            c["name"]: c
            for c in schema.get_columns("teams")
        }

        projects = {
            c["name"]: c
            for c in schema.get_columns("projects")
        }

        self.assertIn("created_by", teams)
        self.assertIn("request_key", teams)
        self.assertIn("request_key", projects)

        self.assertTrue(teams["created_by"]["nullable"])
        self.assertTrue(teams["request_key"]["nullable"])
        self.assertTrue(projects["request_key"]["nullable"])

        self.assertEqual(
            teams["request_key"]["type"].length,
            36,
        )

        self.assertEqual(
            projects["request_key"]["type"].length,
            36,
        )

    # 2. 再適用時のデータ保持
    def test_migration_is_repeatable(self):
        self.migrate()

        key = str(uuid.uuid4())

        self.insert_team(10, 1, key)
        self.insert_project(10, 10, 1, key)

        def snapshot():
            with self.engine.connect() as conn:
                return {
                    table: [
                        dict(row)
                        for row in conn.execute(
                            text(
                                f"SELECT * FROM {table} "
                                "ORDER BY id"
                            )
                        ).mappings()
                    ]
                    for table in (
                        "users",
                        "teams",
                        "projects",
                    )
                }

        before = snapshot()

        self.migrate()
        self.migrate()

        self.assertEqual(snapshot(), before)

    # 3. チームの重複登録防止
    def test_team_registration_uniqueness(self):
        self.migrate()

        key = str(uuid.uuid4())

        self.insert_team(10, 1, key)

        with self.assertRaises(IntegrityError):
            self.insert_team(11, 1, key)

        self.insert_team(12, 1, str(uuid.uuid4()))
        self.insert_team(13, 2, key)

    # 4. プロジェクトの重複登録防止
    def test_project_registration_uniqueness(self):
        self.migrate()

        key = str(uuid.uuid4())

        self.insert_project(10, 1, 1, key)

        with self.assertRaises(IntegrityError):
            self.insert_project(11, 1, 1, key)

        self.insert_project(
            12, 1, 1, str(uuid.uuid4())
        )

        self.insert_project(13, 2, 1, key)
        self.insert_project(14, 1, 2, key)

    # 5. 外部キー制約
    def test_team_creator_foreign_key(self):
        self.migrate()

        with self.assertRaises(IntegrityError):
            self.insert_team(
                10, 99999, str(uuid.uuid4())
            )

    # 6. 不正なインデックスとロールバック
    def test_invalid_index_rolls_back_migration(self):
        before = self.old_rows()

        self.execute(
            """
            CREATE INDEX uq_team_registration_key
            ON teams(name)
            """
        )

        with self.assertRaisesRegex(
            Error,
            "Unexpected registration unique index",
        ):
            self.migrate()

        schema = inspect(self.engine)

        teams = {
            c["name"]
            for c in schema.get_columns("teams")
        }

        projects = {
            c["name"]
            for c in schema.get_columns("projects")
        }

        self.assertNotIn("created_by", teams)
        self.assertNotIn("request_key", teams)
        self.assertNotIn("request_key", projects)

        team_indexes = {
            i["name"]: i
            for i in schema.get_indexes("teams")
        }

        wrong_index = team_indexes[
            "uq_team_registration_key"
        ]

        self.assertFalse(wrong_index["unique"])
        self.assertEqual(
            wrong_index["column_names"],
            ["name"],
        )

        project_indexes = {
            i["name"]
            for i in schema.get_indexes("projects")
        }

        self.assertNotIn(
            "uq_project_registration_key",
            project_indexes,
        )

        self.assertEqual(self.old_rows(), before)

    # 7. 不正なカラム定義の検知
    def test_invalid_column_definition_is_rejected(self):
        before = self.old_rows()

        self.execute(
            """
            ALTER TABLE teams
            ADD COLUMN request_key VARCHAR(10)
            """
        )

        with self.assertRaisesRegex(
            Error,
            "Unexpected registration column definition",
        ):
            self.migrate()

        columns = {
            c["name"]: c
            for c in inspect(
                self.engine
            ).get_columns("teams")
        }

        self.assertEqual(
            columns["request_key"]["type"].length,
            10,
        )

        self.assertNotIn("created_by", columns)
        self.assertEqual(self.old_rows(), before)

    # 8. 不正な外部キー定義の検知
    def test_missing_foreign_key_is_rejected(self):
        before = self.old_rows()

        self.execute(
            """
            ALTER TABLE teams
            ADD COLUMN created_by INTEGER
            """
        )

        with self.assertRaisesRegex(
            Error,
            "Unexpected registration foreign key",
        ):
            self.migrate()

        columns = {
            c["name"]
            for c in inspect(
                self.engine
            ).get_columns("teams")
        }

        self.assertIn("created_by", columns)
        self.assertNotIn("request_key", columns)
        self.assertEqual(self.old_rows(), before)


if __name__ == "__main__":
    unittest.main()