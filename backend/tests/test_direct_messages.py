import importlib
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import test_projects as fixtures
from app import models
from app.db import database


class DirectMessageAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = fixtures.test_engine()
        with patch.object(database, "engine", cls.engine), patch(
            "firebase_admin._apps", {"test": object()}
        ):
            cls.main = importlib.import_module("app.main")

    @classmethod
    def tearDownClass(cls):
        fixtures.close_test_engine(cls.engine)

    def setUp(self):
        models.Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.alice = models.User(firebase_uid="alice", email="alice@example.com", name="Alice")
        self.bob = models.User(firebase_uid="bob", email="bob@example.com", name="Bob")
        self.carol = models.User(firebase_uid="carol", email="carol@example.com", name="Carol")
        self.outsider = models.User(
            firebase_uid="outsider", email="outsider@example.com", name="Outsider"
        )
        self.team = models.Team(name="Team", invite_code="team")
        self.other_team = models.Team(name="Other", invite_code="other")
        self.db.add_all([self.alice, self.bob, self.carol, self.outsider, self.team, self.other_team])
        self.db.flush()
        self.db.add_all([
            models.TeamMember(team_id=self.team.id, user_id=self.alice.id, role="owner"),
            models.TeamMember(team_id=self.team.id, user_id=self.bob.id),
            models.TeamMember(team_id=self.team.id, user_id=self.carol.id),
            models.TeamMember(team_id=self.other_team.id, user_id=self.outsider.id),
        ])
        self.db.commit()

        def override_db():
            yield self.db

        self.main.app.dependency_overrides[database.get_db] = override_db
        self.addCleanup(self.main.app.dependency_overrides.clear)
        self.token_verifier = patch(
            "app.firebase.auth.verify_id_token", side_effect=self.decode_token
        )
        self.token_verifier.start()
        self.addCleanup(self.token_verifier.stop)
        self.client = TestClient(self.main.app, raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def tearDown(self):
        self.db.close()
        models.Base.metadata.drop_all(self.engine)

    @staticmethod
    def decode_token(token, *, check_revoked):
        if check_revoked is not True:
            raise AssertionError("失効確認が無効です")
        if token == "invalid":
            from firebase_admin.auth import InvalidIdTokenError
            raise InvalidIdTokenError("Invalid token")
        return {"uid": token}

    @staticmethod
    def headers(uid):
        return {"Authorization": f"Bearer {uid}"}

    def request(self, method, url, uid="alice", **kwargs):
        return self.client.request(method, url, headers=self.headers(uid), **kwargs)

    def start_conversation(self, uid="alice", target_user_id=None):
        return self.request(
            "POST",
            f"/api/teams/{self.team.id}/conversations",
            uid=uid,
            json={"target_user_id": target_user_id or self.bob.id},
        )

    def test_members_and_conversations_are_scoped_to_team_and_participants(self):
        members = self.request("GET", f"/api/teams/{self.team.id}/direct-members")
        self.assertEqual(members.status_code, 200, members.text)
        self.assertEqual({row["user_id"] for row in members.json()}, {self.bob.id, self.carol.id})

        created = self.start_conversation()
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["other_user_name"], "Bob")
        self.assertEqual(body["other_user_email"], "bob@example.com")
        conversation_id = body["id"]
        reused = self.start_conversation()
        self.assertEqual(reused.status_code, 200, reused.text)
        self.assertEqual(reused.json()["id"], conversation_id)
        self.assertEqual(self.db.query(models.DirectConversation).count(), 1)

        self.assertEqual(
            self.request("GET", f"/api/teams/{self.team.id}/conversations", uid="bob").json()[0]["id"],
            conversation_id,
        )
        self.assertEqual(
            self.request("GET", f"/api/teams/{self.team.id}/conversations", uid="carol").json(),
            [],
        )
        self.assertEqual(
            self.request("GET", f"/api/teams/{self.other_team.id}/conversations").status_code,
            403,
        )

    def test_database_unique_constraint_blocks_duplicate_conversations(self):
        conversation = self.start_conversation().json()
        with self.assertRaises(IntegrityError):
            self.db.add(models.DirectConversation(
                team_id=self.team.id,
                user1_id=conversation["user1_id"],
                user2_id=conversation["user2_id"],
            ))
            self.db.commit()
        self.db.rollback()
        self.assertEqual(self.db.query(models.DirectConversation).count(), 1)

    def test_messages_are_ordered_and_sender_identity_is_server_controlled(self):
        conversation = self.start_conversation().json()
        url = f"/api/teams/{self.team.id}/conversations/{conversation['id']}/messages"
        first = self.request("POST", url, json={"message": "  こんにちは  "})
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(first.json()["message"], "こんにちは")
        self.assertEqual(first.json()["sender_id"], self.alice.id)
        self.assertEqual(first.json()["sender_name"], "Alice")

        spoofed = self.request(
            "POST", url, uid="bob",
            json={"message": "返信", "sender_id": self.alice.id},
        )
        self.assertEqual(spoofed.status_code, 422)
        second = self.request("POST", url, uid="bob", json={"message": "返信"})
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual(second.json()["sender_name"], "Bob")

        listed = self.request("GET", url)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([item["message"] for item in listed.json()], ["こんにちは", "返信"])
        self.assertEqual(
            self.request("GET", url + f"?after_id={first.json()['id']}").json()[0]["id"],
            second.json()["id"],
        )
        latest = self.request(
            "GET", f"/api/teams/{self.team.id}/conversations"
        ).json()[0]
        self.assertEqual(latest["latest_message"], "返信")
        self.assertIsNotNone(latest["latest_message_at"])

    def test_nonparticipants_foreign_users_and_departed_members_are_denied(self):
        conversation = self.start_conversation().json()
        url = f"/api/teams/{self.team.id}/conversations/{conversation['id']}/messages"
        self.assertEqual(self.request("GET", url, uid="carol").status_code, 404)
        self.assertEqual(
            self.request("POST", url, uid="carol", json={"message": "No"}).status_code,
            404,
        )
        self.assertEqual(self.start_conversation(target_user_id=self.outsider.id).status_code, 404)
        self.assertEqual(self.start_conversation(target_user_id=self.alice.id).status_code, 400)

        self.db.query(models.TeamMember).filter_by(
            team_id=self.team.id, user_id=self.bob.id
        ).delete()
        self.db.commit()
        self.assertEqual(self.request("GET", url, uid="bob").status_code, 403)
        self.assertEqual(
            self.request("POST", url, uid="bob", json={"message": "No"}).status_code,
            403,
        )

    @unittest.skipUnless(os.environ.get("PROJECT_TEST_DATABASE_URL"), "PostgreSQL row locks")
    def test_concurrent_channel_writers_wait_before_id_allocation(self):
        project = models.Project(name="Cursor fixture", team_id=self.team.id, created_by=self.alice.id)
        self.db.add(project)
        self.db.commit()
        conversation = self.start_conversation().json()
        streams = [
            ("projects", project.id, "chat_messages", f"/api/teams/{self.team.id}/projects/{project.id}/messages"),
            ("direct_conversations", conversation["id"], "direct_messages",
             f"/api/teams/{self.team.id}/conversations/{conversation['id']}/messages"),
        ]
        for parent, key, table, url in streams:
            with self.subTest(stream=table):
                with self.engine.begin() as holder:
                    # FK KEY SHARE is compatible; only the explicit stream lock should block.
                    holder.execute(text(f"SELECT id FROM {parent} WHERE id=:id FOR NO KEY UPDATE"), {"id": key})
                    before = holder.execute(text(f"SELECT last_value, is_called FROM {table}_id_seq")).one()
                    self.db.execute(text("SET LOCAL lock_timeout = '350ms'"))
                    blocked = self.request("POST", url, json={"message": "contending sender"})
                    self.assertEqual(blocked.status_code, 500)
                    self.db.rollback()
                    after = holder.execute(text(f"SELECT last_value, is_called FROM {table}_id_seq")).one()
                    self.assertEqual(after, before, "a waiting writer must not allocate a cursor")
                first = self.request("POST", url, json={"message": "first"})
                second = self.request("POST", url, uid="bob", json={"message": "second"})
                self.assertEqual((first.status_code, second.status_code), (201, 201))
                page1 = self.request("GET", url + "?after_id=0&limit=1").json()
                page2 = self.request("GET", url + f"?after_id={page1[0]['id']}&limit=1").json()
                self.assertEqual([page1[0]["id"], page2[0]["id"]], [first.json()["id"], second.json()["id"]])

    def test_message_validation_authentication_and_project_chat_compatibility(self):
        conversation = self.start_conversation().json()
        messages_url = (
            f"/api/teams/{self.team.id}/conversations/{conversation['id']}/messages"
        )
        for value in ("", " \t ", "x" * 2001, "bad\x00text"):
            with self.subTest(value=value[:12]):
                response = self.request("POST", messages_url, json={"message": value})
                self.assertEqual(response.status_code, 422)
        accepted = self.request("POST", messages_url, json={"message": "x" * 2000})
        self.assertEqual(accepted.status_code, 201, accepted.text)
        self.assertEqual(
            self.request(
                "POST",
                f"/api/teams/{self.team.id}/conversations",
                json={"target_user_id": self.bob.id, "team_id": self.other_team.id},
            ).status_code,
            422,
        )
        self.assertIn(
            self.client.get(messages_url).status_code,
            (401, 403),
        )

        project = models.Project(name="Project", team_id=self.team.id, created_by=self.alice.id)
        self.db.add(project)
        self.db.commit()
        project_url = f"/api/teams/{self.team.id}/projects/{project.id}/messages"
        created = self.request("POST", project_url, json={"message": "project chat"})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self.request("GET", project_url).json()[0]["message"], "project chat")


if __name__ == "__main__":
    unittest.main()
