"""スケジュール管理統合機能（タスク期限・プロジェクト関連付け・PR #22/23整合性）の自動テスト。"""

from datetime import datetime, timedelta
import unittest
from uuid import uuid4

import test_projects as fixtures
from app import models
from app.submission_provider import ProviderUnavailable
from app.submission_targets import TargetInvalid, register_submission_target
from app.submissions import token_digest
from app.task_review import TaskReviewService
from app.task_review_api import get_gateway_environment
from app.work_environment import SnapshotEditingSessions, WorkEnvironment


class ScheduleManagementAPITests(unittest.TestCase):
    """チームタスクAPI、個人タスク分離、および提出・作業基準整合性を検証する。"""

    setUpClass = classmethod(fixtures.ProjectAPITests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ProjectAPITests.tearDownClass.__func__)
    tearDown = fixtures.ProjectAPITests.tearDown
    request = fixtures.ProjectAPITests.request
    headers = staticmethod(fixtures.ProjectAPITests.headers)
    decode_token = staticmethod(fixtures.ProjectAPITests.decode_token)

    def setUp(self):
        fixtures.ProjectAPITests.setUp(self)
        self.project_a = models.Project(
            name="Schedule Project A",
            team_id=self.team.id,
            created_by=self.owner.id,
        )
        self.project_b = models.Project(
            name="Schedule Project B",
            team_id=self.team.id,
            created_by=self.owner.id,
        )
        self.foreign_project = models.Project(
            name="Foreign Project",
            team_id=self.other_team.id,
            created_by=self.outsider.id,
        )
        self.db.add_all([self.project_a, self.project_b, self.foreign_project])
        self.db.commit()
        self.tasks_url = f"/api/teams/{self.team.id}/tasks"

    def _create_team_task(self, uid="member", **payload):
        body = {
            "title": "スケジュール機能統合タスク",
            "description": "詳細",
            "status": "TODO",
            "assignee_id": self.member.id,
            "project_id": self.project_a.id,
            "start_date": "2026-12-01",
            "due_date": "2026-12-10",
        }
        body.update(payload)
        return self.request("POST", self.tasks_url, uid=uid, json=body)

    def _create_work_basis(self, task_id, project_id, folder_path="assignments/task-1"):
        basis = models.WorkBasis(
            id=str(uuid4()),
            member_id=self.member.id,
            team_id=self.team.id,
            project_id=project_id,
            task_id=task_id,
            workspace_id=str(uuid4()),
            source_generation=1,
            folder_path=folder_path,
            binding_version="a" * 64,
            base_commit="b" * 40,
            policy_version=1,
            created_at=datetime.utcnow(),
            state="ACTIVE",
        )
        self.db.add(basis)
        self.db.commit()
        return basis

    def test_team_task_crud_project_filter_and_date_validation(self):
        # 正常作成
        res_a = self._create_team_task(title="Task A", project_id=self.project_a.id)
        self.assertEqual(res_a.status_code, 200, res_a.text)
        task_a = res_a.json()
        self.assertEqual(task_a["project_id"], self.project_a.id)
        self.assertEqual(task_a["start_date"], "2026-12-01")
        self.assertEqual(task_a["due_date"], "2026-12-10")

        res_b = self._create_team_task(
            title="Task B",
            project_id=self.project_b.id,
            start_date="2026-12-05",
            due_date="2026-12-05",
        )
        self.assertEqual(res_b.status_code, 200, res_b.text)
        task_b = res_b.json()

        # 一覧取得と project_id フィルタ（新しい順）
        all_res = self.request("GET", self.tasks_url)
        self.assertEqual(all_res.status_code, 200)
        self.assertEqual([t["id"] for t in all_res.json()], [task_b["id"], task_a["id"]])

        filtered_res = self.request("GET", f"{self.tasks_url}?project_id={self.project_a.id}")
        self.assertEqual(filtered_res.status_code, 200)
        self.assertEqual([t["id"] for t in filtered_res.json()], [task_a["id"]])

        # 他チームの project_id は作成・取得・更新で 404 拒否
        self.assertEqual(
            self._create_team_task(project_id=self.foreign_project.id).status_code,
            404,
        )
        self.assertEqual(
            self.request("GET", f"{self.tasks_url}?project_id={self.foreign_project.id}").status_code,
            404,
        )
        self.assertEqual(
            self.request(
                "PUT",
                f"{self.tasks_url}/{task_a['id']}",
                json={"title": "Task A", "project_id": self.foreign_project.id},
            ).status_code,
            404,
        )

        # 非メンバー担当者・開始日>期限日の拒否
        self.assertEqual(
            self._create_team_task(assignee_id=self.outsider.id).status_code,
            400,
        )
        self.assertEqual(
            self._create_team_task(start_date="2026-12-15", due_date="2026-12-10").status_code,
            422,
        )

        # 未指定フィールドは PUT で保持される
        patch_res = self.request(
            "PUT",
            f"{self.tasks_url}/{task_a['id']}",
            json={"title": "Task A", "status": "IN_PROGRESS"},
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.text)
        patched = patch_res.json()
        self.assertEqual(patched["status"], "IN_PROGRESS")
        self.assertEqual(patched["project_id"], self.project_a.id)
        self.assertEqual(patched["start_date"], "2026-12-01")
        self.assertEqual(patched["due_date"], "2026-12-10")

        # 更新時の期限逆転拒否
        bad_patch = self.request(
            "PUT",
            f"{self.tasks_url}/{task_a['id']}",
            json={"title": "Task A", "start_date": "2026-12-20"},
        )
        self.assertEqual(bad_patch.status_code, 422)

        # 明示的 None 指定で解除可能（提出先未登録時）
        clear_res = self.request(
            "PUT",
            f"{self.tasks_url}/{task_a['id']}",
            json={"title": "Task A", "project_id": None, "start_date": None, "due_date": None},
        )
        self.assertEqual(clear_res.status_code, 200)
        cleared = clear_res.json()
        self.assertIsNone(cleared["project_id"])
        self.assertIsNone(cleared["start_date"])
        self.assertIsNone(cleared["due_date"])

    def test_personal_tasks_are_isolated_from_team_tasks(self):
        team_task = self._create_team_task(title="Team Only Task").json()
        personal_res = self.request(
            "POST",
            "/api/tasks",
            json={"title": "Personal Task", "description": "", "status": "TODO"},
        )
        self.assertEqual(personal_res.status_code, 200)
        personal_task = personal_res.json()

        listed = self.request("GET", "/api/tasks")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([t["id"] for t in listed.json()], [personal_task["id"]])

        # 個人タスクAPIからチームタスクを変更・削除できない
        self.assertEqual(
            self.request(
                "PUT",
                f"/api/tasks/{team_task['id']}",
                json={"title": "Tampered", "description": "", "status": "TODO"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.request("DELETE", f"/api/tasks/{team_task['id']}").status_code,
            404,
        )

    def test_update_revokes_active_work_basis_and_blocks_target_project_change(self):
        # 担当者変更・プロジェクト変更・DONE遷移で ACTIVE な作業基準を失効させる
        for label, update_payload in (
            ("assignee", {"title": "Basis assignee", "assignee_id": self.owner.id}),
            ("project", {"title": "Basis project", "project_id": self.project_b.id}),
            ("done", {"title": "Basis done", "status": "DONE"}),
        ):
            with self.subTest(case=label):
                task = self._create_team_task(title=f"Basis {label}").json()
                basis = self._create_work_basis(task["id"], self.project_a.id)
                res = self.request(
                    "PUT",
                    f"{self.tasks_url}/{task['id']}",
                    uid="owner",
                    json=update_payload,
                )
                self.assertEqual(res.status_code, 200, res.text)
                self.db.expire_all()
                self.assertEqual(self.db.get(models.WorkBasis, basis.id).state, "REVOKED")

        # 提出先（TaskSubmissionTarget）登録後は project_id 変更・解除を 409 で拒否し、作業基準も保持する
        locked_task = self._create_team_task(title="Locked Project Task").json()
        locked_basis = self._create_work_basis(locked_task["id"], self.project_a.id)
        register_submission_target(
            self.db,
            self.owner,
            team_id=self.team.id,
            project_id=self.project_a.id,
            task_id=locked_task["id"],
            student_id=self.member.id,
            folder_path="assignments/task-1",
        )
        self.db.commit()

        conflict_res = self.request(
            "PUT",
            f"{self.tasks_url}/{locked_task['id']}",
            uid="owner",
            json={"title": "Locked Project Task", "project_id": self.project_b.id},
        )
        self.assertEqual(conflict_res.status_code, 409)
        clear_conflict_res = self.request(
            "PUT",
            f"{self.tasks_url}/{locked_task['id']}",
            uid="owner",
            json={"title": "Locked Project Task", "project_id": None},
        )
        self.assertEqual(clear_conflict_res.status_code, 409)
        # 一方、担当者・プロジェクト同一のままステータス更新は許可され ACTIVE も維持される
        same_proj_res = self.request(
            "PUT",
            f"{self.tasks_url}/{locked_task['id']}",
            uid="owner",
            json={
                "title": "Locked Project Task",
                "status": "IN_PROGRESS",
                "assignee_id": self.member.id,
            },
        )
        self.assertEqual(same_proj_res.status_code, 200, same_proj_res.text)
        self.db.expire_all()
        self.assertEqual(self.db.get(models.Task, locked_task["id"]).project_id, self.project_a.id)
        self.assertEqual(self.db.get(models.WorkBasis, locked_basis.id).state, "ACTIVE")

        # 旧タスク（tasks.project_id=None）に提出先がある場合でも、project_id 未変更のままなら更新可能、別プロジェクト指定は 409
        legacy_target_task = self._create_team_task(title="Legacy Target Task", project_id=None).json()
        register_submission_target(
            self.db,
            self.owner,
            team_id=self.team.id,
            project_id=self.project_a.id,
            task_id=legacy_target_task["id"],
            student_id=self.member.id,
            folder_path="assignments/legacy-target",
        )
        self.db.commit()
        self.assertEqual(
            self.request(
                "PUT",
                f"{self.tasks_url}/{legacy_target_task['id']}",
                uid="owner",
                json={
                    "title": "Legacy Target Task",
                    "status": "IN_PROGRESS",
                    "assignee_id": self.member.id,
                    "project_id": None,
                },
            ).status_code,
            200,
        )
        self.assertEqual(
            self.request(
                "PUT",
                f"{self.tasks_url}/{legacy_target_task['id']}",
                uid="owner",
                json={
                    "title": "Legacy Target Task",
                    "assignee_id": self.member.id,
                    "project_id": self.project_b.id,
                },
            ).status_code,
            409,
        )

        # 別の project_id に紐付いたタスクへの提出先登録は拒否される
        other_proj_task = self._create_team_task(
            title="Bound To B",
            project_id=self.project_b.id,
        ).json()
        with self.assertRaises(TargetInvalid):
            register_submission_target(
                self.db,
                self.owner,
                team_id=self.team.id,
                project_id=self.project_a.id,
                task_id=other_proj_task["id"],
                student_id=self.member.id,
                folder_path="assignments/task-2",
            )

    def test_delete_task_permissions_and_evidence_protection(self):
        # 他メンバーが作成したタスクは一般メンバーでは削除不可、作成者またはオーナーのみ可能
        owner_task = self._create_team_task(uid="owner", title="Owner Task").json()
        self.assertEqual(
            self.request("DELETE", f"{self.tasks_url}/{owner_task['id']}", uid="member").status_code,
            403,
        )
        self.assertEqual(
            self.request("DELETE", f"{self.tasks_url}/{owner_task['id']}", uid="owner").status_code,
            200,
        )
        self.assertIsNone(self.db.get(models.Task, owner_task["id"]))

        # 1) 提出先（TaskSubmissionTarget）のみで作業基準・提出が無い場合は PR #22 仕様通り削除・紐付け解除可
        t_target = self._create_team_task(title="With Target Only").json()
        register_submission_target(
            self.db,
            self.owner,
            team_id=self.team.id,
            project_id=self.project_a.id,
            task_id=t_target["id"],
            student_id=self.member.id,
            folder_path="assignments/del-1",
        )
        self.db.commit()
        self.assertEqual(
            self.request("DELETE", f"{self.tasks_url}/{t_target['id']}", uid="owner").status_code,
            200,
        )
        self.assertIsNone(self.db.get(models.Task, t_target["id"]))
        self.assertIsNone(self.db.get(models.TaskSubmissionTarget, t_target["id"]))

        # 2) WorkBasis がある場合は 409
        t_basis = self._create_team_task(title="With Basis").json()
        self._create_work_basis(t_basis["id"], self.project_a.id)
        self.assertEqual(
            self.request("DELETE", f"{self.tasks_url}/{t_basis['id']}", uid="owner").status_code,
            409,
        )
        self.assertIsNotNone(self.db.get(models.Task, t_basis["id"]))

        # 3) WorkEnvironmentOperation がある場合は 409
        t_op = self._create_team_task(title="With Env Op").json()
        self.db.add(
            models.WorkEnvironmentOperation(
                id=str(uuid4()),
                request_id=str(uuid4()),
                member_id=self.member.id,
                team_id=self.team.id,
                project_id=self.project_a.id,
                task_id=t_op["id"],
                state="IN_PROGRESS",
            )
        )
        self.db.commit()
        self.assertEqual(
            self.request("DELETE", f"{self.tasks_url}/{t_op['id']}", uid="owner").status_code,
            409,
        )
        self.assertIsNotNone(self.db.get(models.Task, t_op["id"]))

        # 4) TaskSubmission がある場合は 409
        t_sub = self._create_team_task(title="With Submission").json()
        now = datetime.utcnow()
        permit = models.SubmissionPermit(
            id=str(uuid4()),
            token_digest="c" * 64,
            student_id=self.member.id,
            team_id=self.team.id,
            project_id=self.project_a.id,
            task_id=t_sub["id"],
            editing_session_id=str(uuid4()),
            folder_path="assignments/del-4",
            purpose="TASK_SUBMISSION",
            created_at=now,
            expires_at=now + timedelta(minutes=10),
        )
        self.db.add(permit)
        self.db.flush()
        self.db.add(
            models.TaskSubmission(
                id=str(uuid4()),
                student_id=self.member.id,
                team_id=self.team.id,
                project_id=self.project_a.id,
                task_id=t_sub["id"],
                request_id=str(uuid4()),
                editing_session_id=permit.editing_session_id,
                permit_id=permit.id,
                permit_digest=permit.token_digest,
                folder_path="assignments/del-4",
                state="PROCESSING",
                created_at=now,
            )
        )
        self.db.commit()
        self.assertEqual(
            self.request("DELETE", f"{self.tasks_url}/{t_sub['id']}", uid="owner").status_code,
            409,
        )
        self.assertIsNotNone(self.db.get(models.Task, t_sub["id"]))

    def test_work_basis_revocation_invalidates_session_and_editor_access(self):
        # 担当者変更・プロジェクト変更・DONE遷移による WorkBasis 失効後、
        # 旧編集セッション（WorkEditingSession）および発行済み編集アクセス（WorkEditorAccess）が
        # /api/editor-gateway/{workspace_id} で即座に拒否されることを検証する。
        for idx, (label, use_target, update_payload) in enumerate(
            (
                ("assignee", True, {"title": "Session assignee", "assignee_id": self.owner.id}),
                (
                    "project",
                    False,
                    {
                        "title": "Session project",
                        "assignee_id": self.member.id,
                        "project_id": self.project_b.id,
                    },
                ),
                (
                    "done",
                    True,
                    {
                        "title": "Session done",
                        "assignee_id": self.member.id,
                        "status": "DONE",
                    },
                ),
            )
        ):
            raw_token = f"T{idx:02d}" + "A" * 40
            with self.subTest(case=label):
                task = self._create_team_task(title=f"Session {label}").json()
                folder_path = f"assignments/sess-{idx}"
                if use_target:
                    register_submission_target(
                        self.db,
                        self.owner,
                        team_id=self.team.id,
                        project_id=self.project_a.id,
                        task_id=task["id"],
                        student_id=self.member.id,
                        folder_path=folder_path,
                    )
                    self.db.commit()

                basis = self._create_work_basis(task["id"], self.project_a.id, folder_path=folder_path)
                now = datetime.utcnow()
                session = models.WorkEditingSession(
                    id=str(uuid4()),
                    basis_id=basis.id,
                    member_id=self.member.id,
                    capture_policy="SAVED_SNAPSHOT_V1",
                    expires_at=now + timedelta(minutes=10),
                )
                self.db.add(models.WorkWorkspaceRevision(workspace_id=basis.workspace_id, generation=1))
                self.db.add(session)
                self.db.flush()
                self.db.add(
                    models.WorkEditorAccess(
                        token_digest=token_digest(raw_token),
                        session_id=session.id,
                        workspace_id=basis.workspace_id,
                        expires_at=now + timedelta(seconds=60),
                    )
                )
                self.db.commit()

                # 編集アクセスゲートを有効化（更新前の状態または target 登録ありのケースで有効性を確認）
                sessions = SnapshotEditingSessions(self.db)
                gateway_env = WorkEnvironment(TaskReviewService(self.db), sessions, editor_gateway=True)
                self.main.app.dependency_overrides[get_gateway_environment] = (lambda env: (lambda: env))(gateway_env)
                cookie_header = {"Cookie": f"work_editor_{basis.workspace_id}={raw_token}"}

                if use_target:
                    sessions.verify_workspace(basis.workspace_id, session.id)
                    pre_gate = self.client.get(
                        f"/api/editor-gateway/{basis.workspace_id}",
                        headers=cookie_header,
                    )
                    self.assertEqual(pre_gate.status_code, 204, pre_gate.text)

                res = self.request(
                    "PUT",
                    f"{self.tasks_url}/{task['id']}",
                    uid="owner",
                    json=update_payload,
                )
                self.assertEqual(res.status_code, 200, res.text)
                self.db.expire_all()
                self.assertEqual(self.db.get(models.WorkBasis, basis.id).state, "REVOKED")

                with self.assertRaises(ProviderUnavailable):
                    sessions.verify_workspace(basis.workspace_id, session.id)

                post_gate = self.client.get(
                    f"/api/editor-gateway/{basis.workspace_id}",
                    headers=cookie_header,
                )
                self.assertEqual(post_gate.status_code, 503)


if __name__ == "__main__":
    unittest.main()
