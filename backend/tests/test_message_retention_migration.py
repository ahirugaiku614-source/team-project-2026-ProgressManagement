import os
from pathlib import Path
import unittest

from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

import test_projects as fixtures
from app import models


@unittest.skipUnless(
    os.environ.get("PROJECT_TEST_DATABASE_URL"),
    "Requires an isolated PostgreSQL migration database",
)
class MessageRetentionMigrationTests(unittest.TestCase):
    def test_indexes_are_added_idempotently_without_deleting_messages(self):
        engine = fixtures.test_engine()
        self.addCleanup(fixtures.close_test_engine, engine)
        models.Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        self.addCleanup(db.close)
        alice = models.User(firebase_uid="retention-user", email="retention@example.com")
        bob = models.User(firebase_uid="retention-user-2", email="retention2@example.com")
        team = models.Team(name="Retention", invite_code="retention")
        db.add_all([alice, bob, team])
        db.flush()
        project = models.Project(name="Retention", team_id=team.id, created_by=alice.id)
        conversation = models.DirectConversation(
            team_id=team.id,
            user1_id=min(alice.id, bob.id),
            user2_id=max(alice.id, bob.id),
        )
        db.add_all([project, conversation])
        db.flush()
        db.add_all([
            models.ChatMessage(project_id=project.id, user_id=alice.id, message="keep"),
            models.DirectMessage(
                conversation_id=conversation.id,
                sender_id=alice.id,
                message="keep",
            ),
        ])
        db.commit()

        migration = (
            Path(__file__).parents[1] / "migrations/007_message_retention_indexes.sql"
        ).read_text(encoding="utf-8")
        for _ in range(2):
            raw_connection = engine.raw_connection()
            try:
                with raw_connection.cursor() as cursor:
                    cursor.execute(migration)
                raw_connection.commit()
            except Exception:
                raw_connection.rollback()
                raise
            finally:
                raw_connection.close()

        schema = inspect(engine)
        self.assertIn(
            "ix_chat_messages_created_at_id",
            {index["name"] for index in schema.get_indexes("chat_messages")},
        )
        self.assertIn(
            "ix_direct_messages_created_at_id",
            {index["name"] for index in schema.get_indexes("direct_messages")},
        )
        with engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT count(*) FROM chat_messages")).scalar_one(), 1)
            self.assertEqual(connection.execute(text("SELECT count(*) FROM direct_messages")).scalar_one(), 1)


if __name__ == "__main__":
    unittest.main()
