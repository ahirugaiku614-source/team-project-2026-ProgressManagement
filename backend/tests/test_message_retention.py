import os
import threading
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import test_projects as fixtures
from app import models
from app.message_retention import RETENTION_CLEANUP_LOCK_ID, delete_expired_messages
from app.message_retention_scheduler import (
    MessageRetentionScheduler,
    _release_scheduler_lock,
    _try_acquire_scheduler_lock,
)


class MessageRetentionTests(unittest.TestCase):
    def setUp(self):
        self.engine = fixtures.test_engine()
        models.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        self.db = self.session_factory()
        self.alice = models.User(firebase_uid="alice", email="alice@example.com")
        self.bob = models.User(firebase_uid="bob", email="bob@example.com")
        self.team = models.Team(name="Retention team", invite_code="retention-team")
        self.db.add_all([self.alice, self.bob, self.team])
        self.db.flush()
        self.project = models.Project(
            name="Retention project",
            team_id=self.team.id,
            created_by=self.alice.id,
        )
        self.conversation = models.DirectConversation(
            team_id=self.team.id,
            user1_id=min(self.alice.id, self.bob.id),
            user2_id=max(self.alice.id, self.bob.id),
        )
        self.db.add_all([self.project, self.conversation])
        self.db.commit()
        self.now = datetime(2026, 12, 2, 12, 0, 0)

    def tearDown(self):
        self.db.close()
        models.Base.metadata.drop_all(self.engine)
        fixtures.close_test_engine(self.engine)

    def add_project_message(self, created_at, updated_at=None):
        message = models.ChatMessage(
            project_id=self.project.id,
            user_id=self.alice.id,
            message="project message",
            created_at=created_at,
            updated_at=updated_at or created_at,
        )
        self.db.add(message)
        self.db.commit()
        return message.id

    def add_direct_message(self, created_at, updated_at=None):
        message = models.DirectMessage(
            conversation_id=self.conversation.id,
            sender_id=self.alice.id,
            message="direct message",
            created_at=created_at,
            updated_at=updated_at or created_at,
        )
        self.db.add(message)
        self.db.commit()
        return message.id

    def test_29_day_messages_remain_and_30_day_messages_expire_by_created_at(self):
        project_29_days = self.add_project_message(self.now - timedelta(days=29))
        project_30_days = self.add_project_message(
            self.now - timedelta(days=30),
            updated_at=self.now,
        )
        direct_29_days = self.add_direct_message(
            self.now - timedelta(days=29),
            updated_at=self.now - timedelta(days=40),
        )
        direct_30_days = self.add_direct_message(self.now - timedelta(days=30))

        result = delete_expired_messages(self.session_factory, now=self.now)

        self.assertEqual(result, {"project_deleted": 1, "direct_deleted": 1})
        self.db.expire_all()
        self.assertIsNotNone(self.db.get(models.ChatMessage, project_29_days))
        self.assertIsNone(self.db.get(models.ChatMessage, project_30_days))
        self.assertIsNotNone(self.db.get(models.DirectMessage, direct_29_days))
        self.assertIsNone(self.db.get(models.DirectMessage, direct_30_days))

    def test_new_messages_are_preserved_while_both_tables_are_cleaned(self):
        expired_project = self.add_project_message(self.now - timedelta(days=31))
        expired_direct = self.add_direct_message(self.now - timedelta(days=31))
        new_project = self.add_project_message(self.now)
        new_direct = self.add_direct_message(self.now)

        result = delete_expired_messages(self.session_factory, now=self.now)

        self.assertEqual(result, {"project_deleted": 1, "direct_deleted": 1})
        self.db.expire_all()
        self.assertIsNone(self.db.get(models.ChatMessage, expired_project))
        self.assertIsNone(self.db.get(models.DirectMessage, expired_direct))
        self.assertIsNotNone(self.db.get(models.ChatMessage, new_project))
        self.assertIsNotNone(self.db.get(models.DirectMessage, new_direct))

    def test_large_expired_sets_are_deleted_in_batches(self):
        for _ in range(3):
            self.add_project_message(self.now - timedelta(days=31))
            self.add_direct_message(self.now - timedelta(days=31))

        result = delete_expired_messages(self.session_factory, now=self.now, batch_size=1)

        self.assertEqual(result, {"project_deleted": 3, "direct_deleted": 3})
        self.assertEqual(self.db.query(models.ChatMessage).count(), 0)
        self.assertEqual(self.db.query(models.DirectMessage).count(), 0)

    def test_failure_after_project_deletes_rolls_back_both_tables(self):
        project_message = self.add_project_message(self.now - timedelta(days=31))
        direct_message = self.add_direct_message(self.now - timedelta(days=31))
        from app import message_retention

        original_delete = message_retention._delete_expired_in_batches

        def fail_on_direct_messages(session, model, cutoff, batch_size):
            if model is models.DirectMessage:
                raise RuntimeError("simulated delete failure")
            return original_delete(session, model, cutoff, batch_size)

        with patch(
            "app.message_retention._delete_expired_in_batches",
            side_effect=fail_on_direct_messages,
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated delete failure"):
                delete_expired_messages(self.session_factory, now=self.now)

        self.db.expire_all()
        self.assertIsNotNone(self.db.get(models.ChatMessage, project_message))
        self.assertIsNotNone(self.db.get(models.DirectMessage, direct_message))

    def test_scheduler_is_not_started_for_non_postgresql_test_database(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        cleanup = Mock()
        scheduler = MessageRetentionScheduler(engine, cleanup=cleanup)

        self.assertFalse(scheduler.start())
        scheduler.stop()
        cleanup.assert_not_called()

    @unittest.skipUnless(
        os.environ.get("PROJECT_TEST_DATABASE_URL"),
        "Requires an isolated PostgreSQL database for scheduler lifecycle testing",
    )
    def test_scheduler_runs_cleanup_on_start_and_after_restart(self):
        calls = 0
        calls_lock = threading.Lock()
        first_cleanup = threading.Event()
        restarted_cleanup = threading.Event()

        def cleanup():
            nonlocal calls
            with calls_lock:
                calls += 1
                if calls == 1:
                    first_cleanup.set()
                elif calls == 2:
                    restarted_cleanup.set()

        scheduler = MessageRetentionScheduler(
            self.engine, cleanup=cleanup, interval_seconds=86400, retry_seconds=0.01
        )
        try:
            self.assertTrue(scheduler.start())
            self.assertTrue(first_cleanup.wait(timeout=5))
            scheduler.stop()
            self.assertTrue(scheduler.start())
            self.assertTrue(restarted_cleanup.wait(timeout=5))
        finally:
            scheduler.stop()

        self.assertEqual(calls, 2)

    @unittest.skipUnless(
        os.environ.get("PROJECT_TEST_DATABASE_URL"),
        "Requires an isolated PostgreSQL database for advisory-lock testing",
    )
    def test_multiple_schedulers_and_cleanup_runs_are_serialized(self):
        scheduler_connection_1 = self.engine.connect()
        scheduler_connection_2 = self.engine.connect()
        self.addCleanup(scheduler_connection_1.close)
        self.addCleanup(scheduler_connection_2.close)

        self.assertTrue(_try_acquire_scheduler_lock(scheduler_connection_1))
        self.assertFalse(_try_acquire_scheduler_lock(scheduler_connection_2))
        _release_scheduler_lock(scheduler_connection_1)
        self.assertTrue(_try_acquire_scheduler_lock(scheduler_connection_2))
        _release_scheduler_lock(scheduler_connection_2)

        cleanup_connection = self.engine.connect()
        transaction = cleanup_connection.begin()
        self.addCleanup(cleanup_connection.close)
        self.addCleanup(transaction.rollback)
        cleanup_connection.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": RETENTION_CLEANUP_LOCK_ID},
        )
        result = delete_expired_messages(self.session_factory, now=self.now)
        self.assertEqual(result, {"project_deleted": 0, "direct_deleted": 0})


if __name__ == "__main__":
    unittest.main()
