import os
from pathlib import Path
import unittest

from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

import test_projects as fixtures
from app import models
from app.db.database import create_startup_tables


@unittest.skipUnless(
    os.environ.get("PROJECT_TEST_DATABASE_URL"),
    "Requires isolated PostgreSQL migration database",
)
class DirectMessagesMigrationTests(unittest.TestCase):
    def setUp(self):
        self.engine = fixtures.test_engine()
        self.addCleanup(fixtures.close_test_engine, self.engine)
        create_startup_tables(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.addCleanup(self.db.close)
        self.alice = models.User(firebase_uid="alice", email="alice@example.com")
        self.bob = models.User(firebase_uid="bob", email="bob@example.com")
        self.team = models.Team(name="Team", invite_code="team")
        self.db.add_all([self.alice, self.bob, self.team])
        self.db.commit()

    def migrate(self):
        script = (
            Path(__file__).parents[1] / "migrations/016_direct_messages.sql"
        ).read_text(encoding="utf-8")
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

    def test_startup_skips_tables_and_migration_adds_constrained_schema(self):
        schema = inspect(self.engine)
        self.assertFalse(schema.has_table("direct_conversations"))
        self.assertFalse(schema.has_table("direct_messages"))

        self.migrate()
        schema = inspect(self.engine)
        self.assertEqual(
            {fk["referred_table"] for fk in schema.get_foreign_keys("direct_conversations")},
            {"teams", "users"},
        )
        self.assertEqual(
            {fk["referred_table"] for fk in schema.get_foreign_keys("direct_messages")},
            {"direct_conversations", "users"},
        )
        self.assertIn(
            "ix_direct_messages_conversation_created",
            {index["name"] for index in schema.get_indexes("direct_messages")},
        )

        conversation = models.DirectConversation(
            team_id=self.team.id,
            user1_id=min(self.alice.id, self.bob.id),
            user2_id=max(self.alice.id, self.bob.id),
        )
        self.db.add(conversation)
        self.db.commit()
        for invalid in (
            models.DirectConversation(
                team_id=self.team.id, user1_id=self.alice.id, user2_id=self.alice.id
            ),
            models.DirectMessage(
                conversation_id=conversation.id, sender_id=self.alice.id, message="  "
            ),
            models.DirectMessage(
                conversation_id=conversation.id, sender_id=self.alice.id, message="x" * 2001
            ),
        ):
            with self.subTest(invalid=type(invalid).__name__):
                with self.assertRaises(SQLAlchemyError):
                    self.db.add(invalid)
                    self.db.commit()
                self.db.rollback()


if __name__ == "__main__":
    unittest.main()
