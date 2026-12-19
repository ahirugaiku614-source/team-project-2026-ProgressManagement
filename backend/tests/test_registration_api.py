
"""PR #23 チーム・プロジェクト登録APIの自動テスト。"""

import importlib
import os
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from test_projects import (
    models,
    database,
    test_engine,
    close_test_engine,
)


class RegistrationAPITests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        database_url = os.environ.get(
            "PROJECT_TEST_DATABASE_URL"
        )

        # PostgreSQLを使用する場合は専用DBに限定する
        if database_url:
            url = make_url(database_url)

            if (
                url.get_backend_name() != "postgresql"
                or url.database != "pr23_fresh_db"
            ):
                raise RuntimeError(
                    "Use the dedicated pr23_fresh_db database"
                )

        cls.engine = test_engine()

        cls.addClassCleanup(
            close_test_engine,
            cls.engine,
        )

        # 本番用DB・Firebase認証情報を使用しない
        with patch.object(
            database, "engine", cls.engine
        ), patch(
            "firebase_admin._apps",
            {"test": object()},
        ):
            cls.main = importlib.import_module(
                "app.main"
            )

    def setUp(self):
        models.Base.metadata.create_all(self.engine)

        self.addCleanup(
            models.Base.metadata.drop_all,
            self.engine,
        )

        self.db = sessionmaker(
            bind=self.engine
        )()

        self.addCleanup(self.db.close)

        # テスト用ユーザー
        self.owner = models.User(
            firebase_uid="registration-owner",
            email="registration-owner@example.com",
        )

        self.member = models.User(
            firebase_uid="registration-member",
            email="registration-member@example.com",
        )

        self.outsider = models.User(
            firebase_uid="registration-outsider",
            email="registration-outsider@example.com",
        )

        self.db.add_all([
            self.owner,
            self.member,
            self.outsider,
        ])

        self.db.flush()

        # テスト用の既存チーム
        self.team = models.Team(
            name="Existing Team",
            description="Existing team description",
            invite_code="registration-invite-a",
            created_by=self.owner.id,
        )

        self.other_team = models.Team(
            name="Other Team",
            invite_code="registration-invite-b",
            created_by=self.outsider.id,
        )

        self.db.add_all([
            self.team,
            self.other_team,
        ])

        self.db.flush()

        self.db.add_all([
            models.TeamMember(
                team_id=self.team.id,
                user_id=self.owner.id,
                role="owner",
            ),
            models.TeamMember(
                team_id=self.team.id,
                user_id=self.member.id,
                role="member",
            ),
            models.TeamMember(
                team_id=self.other_team.id,
                user_id=self.outsider.id,
                role="owner",
            ),
        ])

        self.db.commit()

        self.owner_id = self.owner.id
        self.member_id = self.member.id
        self.outsider_id = self.outsider.id
        self.team_id = self.team.id
        self.other_team_id = self.other_team.id

        def override_db():
            yield self.db

        overrides = self.main.app.dependency_overrides
        previous_overrides = overrides.copy()

        def restore_overrides():
            overrides.clear()
            overrides.update(previous_overrides)

        self.addCleanup(restore_overrides)

        overrides[database.get_db] = override_db

        # Firebase外部認証だけを模擬する
        self.token_verifier = patch(
            "app.firebase.auth.verify_id_token",
            side_effect=self.decode_token,
        )

        self.token_verifier.start()

        self.addCleanup(
            self.token_verifier.stop
        )

        self.engine_patch = patch.object(
            self.main,
            "engine",
            self.engine,
        )

        self.engine_patch.start()

        self.addCleanup(
            self.engine_patch.stop
        )

        self.client = TestClient(
            self.main.app,
            raise_server_exceptions=False,
        )

        self.client.__enter__()

        self.addCleanup(
            self.client.__exit__,
            None,
            None,
            None,
        )

    @staticmethod
    def decode_token(token, *, check_revoked):
        if check_revoked is not True:
            raise AssertionError("失効確認が無効です")
        if token == "invalid":
            from firebase_admin.auth import InvalidIdTokenError
            raise InvalidIdTokenError("Invalid token")

        return {"uid": token}

    @staticmethod
    def new_key():
        return str(uuid.uuid4())

    @staticmethod
    def headers(uid):
        return {
            "Authorization": f"Bearer {uid}"
        }

    def request(
        self,
        method,
        url,
        uid="registration-owner",
        **kwargs,
    ):
        return self.client.request(
            method,
            url,
            headers=self.headers(uid),
            **kwargs,
        )

    def team_count(self):
        return self.db.query(
            models.Team
        ).count()

    def project_count(self):
        return self.db.query(
            models.Project
        ).count()

    def membership_count(self, team_id, user_id):
        return self.db.query(
            models.TeamMember
        ).filter_by(
            team_id=team_id,
            user_id=user_id,
        ).count()

    def create_team(
        self,
        name="Registration Team",
        key=None,
        uid="registration-owner",
    ):
        payload = {
            "name": name,
            "description": "Registration API test",
            "request_key": key or self.new_key(),
        }

        return self.request(
            "POST",
            "/api/teams",
            uid=uid,
            json=payload,
        )

    def create_project(
        self,
        team_id=None,
        name="Registration Project",
        key=None,
        uid="registration-owner",
    ):
        if team_id is None:
            team_id = self.team_id

        payload = {
            "name": name,
            "description": "Registration API test",
            "request_key": key or self.new_key(),
        }

        return self.request(
            "POST",
            f"/api/teams/{team_id}/projects",
            uid=uid,
            json=payload,
        )

    def join_team(
        self,
        invite_code="registration-invite-a",
        uid="registration-outsider",
    ):
        return self.request(
            "POST",
            "/api/teams/join",
            uid=uid,
            json={
                "invite_code": invite_code,
            },
        )

    def assert_team_created(self, response):
        self.assertEqual(
            response.status_code,
            200,
            response.text,
        )

        return response.json()

    def assert_project_created(self, response):
        self.assertEqual(
            response.status_code,
            201,
            response.text,
        )

        return response.json()

    # 1. 新規チームの作成
    def test_create_new_team(self):
        before = self.team_count()

        key = self.new_key()

        response = self.create_team(
            key=key,
        )

        team = self.assert_team_created(
            response
        )

        self.assertIsInstance(team.get("invite_code"), str)
        self.assertTrue(team["invite_code"])

        self.assertEqual(
            self.team_count(),
            before + 1,
        )

        stored = self.db.get(
            models.Team,
            team["id"],
        )

        self.assertEqual(
            stored.created_by,
            self.owner_id,
        )

        self.assertEqual(
            stored.request_key,
            key,
        )
        self.assertEqual(
            stored.invite_code,
            team["invite_code"],
        )

        membership = self.db.query(
            models.TeamMember
        ).filter_by(
            team_id=team["id"],
            user_id=self.owner_id,
        ).one()

        self.assertEqual(
            membership.role,
            "owner",
        )

    def test_user_teams_include_invite_codes_only_for_members(self):
        owner_response = self.request(
            "GET",
            "/api/teams",
            uid="registration-owner",
        )

        self.assertEqual(
            owner_response.status_code,
            200,
            owner_response.text,
        )

        owner_teams = owner_response.json()
        owner_team = next(
            team for team in owner_teams
            if team["id"] == self.team_id
        )
        self.assertEqual(
            owner_team["invite_code"],
            self.team.invite_code,
        )
        self.assertNotIn(
            self.other_team_id,
            [team["id"] for team in owner_teams],
        )

        member_response = self.request(
            "GET",
            "/api/teams",
            uid="registration-member",
        )
        self.assertEqual(
            member_response.status_code,
            200,
            member_response.text,
        )
        self.assertEqual(
            member_response.json()[0]["invite_code"],
            self.team.invite_code,
        )

        outsider_response = self.request(
            "GET",
            "/api/teams",
            uid="registration-outsider",
        )
        self.assertEqual(
            outsider_response.status_code,
            200,
            outsider_response.text,
        )
        self.assertNotIn(
            self.team_id,
            [team["id"] for team in outsider_response.json()],
        )

    # 2. チームの重複作成防止
    def test_team_request_key_is_idempotent(self):
        before = self.team_count()

        key = self.new_key()

        first = self.assert_team_created(
            self.create_team(key=key)
        )

        second = self.assert_team_created(
            self.create_team(key=key)
        )

        self.assertEqual(
            first["id"],
            second["id"],
        )

        self.assertEqual(
            self.team_count(),
            before + 1,
        )

        self.assertEqual(
            self.membership_count(
                first["id"],
                self.owner_id,
            ),
            1,
        )

    # 3. 同じ操作IDで異なるチーム名を拒否
    def test_team_key_conflict(self):
        before = self.team_count()

        key = self.new_key()

        first = self.assert_team_created(
            self.create_team(
                name="First Team",
                key=key,
            )
        )

        response = self.create_team(
            name="Different Team",
            key=key,
        )

        self.assertEqual(
            response.status_code,
            409,
            response.text,
        )

        self.assertEqual(
            self.team_count(),
            before + 1,
        )

        stored = self.db.get(
            models.Team,
            first["id"],
        )

        self.assertEqual(
            stored.name,
            "First Team",
        )

    # 4. 新規プロジェクトの作成
    def test_create_new_project(self):
        before = self.project_count()

        key = self.new_key()

        project = self.assert_project_created(
            self.create_project(key=key)
        )

        self.assertEqual(
            self.project_count(),
            before + 1,
        )

        stored = self.db.get(
            models.Project,
            project["id"],
        )

        self.assertEqual(
            stored.team_id,
            self.team_id,
        )

        self.assertEqual(
            stored.created_by,
            self.owner_id,
        )

        self.assertEqual(
            stored.request_key,
            key,
        )

    # 5. プロジェクトの重複作成防止
    def test_project_request_key_is_idempotent(self):
        before = self.project_count()

        key = self.new_key()

        first = self.assert_project_created(
            self.create_project(key=key)
        )

        second = self.assert_project_created(
            self.create_project(key=key)
        )

        self.assertEqual(
            first["id"],
            second["id"],
        )

        self.assertEqual(
            self.project_count(),
            before + 1,
        )

    # 6. 同じ操作IDで異なるプロジェクト名を拒否
    def test_project_key_conflict(self):
        before = self.project_count()

        key = self.new_key()

        first = self.assert_project_created(
            self.create_project(
                name="First Project",
                key=key,
            )
        )

        response = self.create_project(
            name="Different Project",
            key=key,
        )

        self.assertEqual(
            response.status_code,
            409,
            response.text,
        )

        self.assertEqual(
            self.project_count(),
            before + 1,
        )

        stored = self.db.get(
            models.Project,
            first["id"],
        )

        self.assertEqual(
            stored.name,
            "First Project",
        )

    # 7. 登録済みユーザーによる追加登録
    def test_registered_user_can_register_again(self):
        existing = self.assert_project_created(
            self.create_project(
                name="Existing Project",
            )
        )

        teams_before = self.team_count()
        projects_before = self.project_count()

        team = self.assert_team_created(
            self.create_team(
                name="Additional Team",
            )
        )

        project = self.assert_project_created(
            self.create_project(
                team_id=team["id"],
                name="Additional Project",
            )
        )

        self.assertEqual(
            self.team_count(),
            teams_before + 1,
        )

        self.assertEqual(
            self.project_count(),
            projects_before + 1,
        )

        self.assertEqual(
            project["team_id"],
            team["id"],
        )

        self.assertIsNotNone(
            self.db.get(
                models.Project,
                existing["id"],
            )
        )

    # 8. 招待コードによるチーム参加
    def test_join_existing_team(self):
        teams_before = self.team_count()

        existing = self.assert_project_created(
            self.create_project(
                name="Shared Existing Project",
            )
        )

        projects_before = self.project_count()

        response = self.join_team()

        self.assertEqual(
            response.status_code,
            200,
            response.text,
        )

        self.assertEqual(
            response.json()["id"],
            self.team_id,
        )
        self.assertEqual(
            response.json()["invite_code"],
            self.team.invite_code,
        )

        self.assertEqual(
            self.membership_count(
                self.team_id,
                self.outsider_id,
            ),
            1,
        )

        # 既存プロジェクトを利用できること
        response = self.request(
            "GET",
            f"/api/teams/{self.team_id}/projects",
            uid="registration-outsider",
        )

        self.assertEqual(
            response.status_code,
            200,
            response.text,
        )

        project_ids = [
            project["id"]
            for project in response.json()
        ]

        self.assertIn(
            existing["id"],
            project_ids,
        )

        self.assertEqual(
            self.team_count(),
            teams_before,
        )

        self.assertEqual(
            self.project_count(),
            projects_before,
        )

    def test_invalid_invite_code_is_rejected(self):
        response = self.join_team(
            invite_code="invalid-registration-invite",
        )

        self.assertEqual(
            response.status_code,
            404,
            response.text,
        )
        self.assertEqual(
            response.json()["detail"],
            "Invalid invitation code.",
        )
        self.assertEqual(
            self.membership_count(
                self.team_id,
                self.outsider_id,
            ),
            0,
        )

    # 9. 同じチームへの重複参加防止
    def test_duplicate_team_membership_is_prevented(self):
        teams_before = self.team_count()
        projects_before = self.project_count()

        first = self.join_team()

        self.assertEqual(
            first.status_code,
            200,
            first.text,
        )

        second = self.join_team()

        # 既存所属の返却または重複参加の拒否
        self.assertIn(
            second.status_code,
            (200, 400, 409),
            second.text,
        )

        if second.status_code == 200:
            self.assertEqual(
                second.json()["id"],
                self.team_id,
            )

        self.assertEqual(
            self.membership_count(
                self.team_id,
                self.outsider_id,
            ),
            1,
        )

        self.assertEqual(
            self.team_count(),
            teams_before,
        )

        self.assertEqual(
            self.project_count(),
            projects_before,
        )

    # 10. 所属済みチームへのプロジェクト追加
    def test_member_can_add_project_to_existing_team(self):
        teams_before = self.team_count()
        projects_before = self.project_count()

        project = self.assert_project_created(
            self.create_project(
                name="Member Additional Project",
                uid="registration-member",
            )
        )

        self.assertEqual(
            project["team_id"],
            self.team_id,
        )

        self.assertEqual(
            project["created_by"],
            self.member_id,
        )

        self.assertEqual(
            self.team_count(),
            teams_before,
        )

        self.assertEqual(
            self.project_count(),
            projects_before + 1,
        )

    # 11. 未所属チームへの不正登録を拒否
    def test_nonmember_cannot_create_project(self):
        before = self.project_count()

        response = self.create_project(
            team_id=self.team_id,
            uid="registration-outsider",
        )

        self.assertEqual(
            response.status_code,
            403,
            response.text,
        )

        self.assertEqual(
            self.project_count(),
            before,
        )

    # 12. ユーザー・チーム間の操作ID分離
    def test_request_keys_are_isolated(self):
        teams_before = self.team_count()
        projects_before = self.project_count()

        key = self.new_key()

        first_team = self.assert_team_created(
            self.create_team(
                key=key,
                uid="registration-owner",
            )
        )

        second_team = self.assert_team_created(
            self.create_team(
                key=key,
                uid="registration-member",
            )
        )

        self.assertNotEqual(
            first_team["id"],
            second_team["id"],
        )

        first_project = self.assert_project_created(
            self.create_project(
                key=key,
                uid="registration-owner",
            )
        )

        second_project = self.assert_project_created(
            self.create_project(
                key=key,
                uid="registration-member",
            )
        )

        third_project = self.assert_project_created(
            self.create_project(
                team_id=first_team["id"],
                key=key,
                uid="registration-owner",
            )
        )

        self.assertEqual(
            len({
                first_project["id"],
                second_project["id"],
                third_project["id"],
            }),
            3,
        )

        self.assertEqual(
            self.team_count(),
            teams_before + 2,
        )

        self.assertEqual(
            self.project_count(),
            projects_before + 3,
        )


if __name__ == "__main__":
    unittest.main()
