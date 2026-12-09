"""タスクごとの提出対象フォルダ自動準備に関するバックエンド検証テスト。"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_task_review as internal
import test_work_environment as fixtures
from app import models
from app.submission_provider import ProviderUnavailable
from app.submission_scope import SubmissionTarget
from app.workspace_files import LinuxWorkspaces


class _RecordingWorkspaces(internal.FakeWorkspaces):
    """スナップショットファイル群と空の対象フォルダ準備を記録するテスト用作業環境。"""

    def __init__(self):
        super().__init__()
        self.snapshots = {}
        self.prepared_dirs = {}
        self.fail_next = False
        self.unchanged = lambda basis, **kw: True

    def initialize_from_snapshot(self, target, base, basis_id, files):
        if self.fail_next:
            self.fail_next = False
            raise ProviderUnavailable("synthetic initialization failure")
        proof = self.initialize(target, base, basis_id)
        self.snapshots[proof.workspace_id] = dict(files)
        dirs = {target.folder_path}
        for path in files:
            if "/" in path:
                dirs.add(path.rsplit("/", 1)[0])
        self.prepared_dirs[proof.workspace_id] = dirs
        return proof


class TaskWorkspaceInitializationTests(unittest.TestCase):
    setUpClass = fixtures.EnvironmentTests.__dict__["setUpClass"]
    tearDownClass = fixtures.EnvironmentTests.__dict__["tearDownClass"]
    tearDown = fixtures.EnvironmentTests.tearDown
    headers = staticmethod(fixtures.EnvironmentTests.headers)
    decode_token = staticmethod(fixtures.EnvironmentTests.decode_token)
    register = fixtures.EnvironmentTests.register

    def setUp(self):
        fixtures.EnvironmentTests.setUp(self)
        self.workspaces = _RecordingWorkspaces()
        self.service.workspaces = self.workspaces
        self.sessions.workspaces = self.workspaces
        self.runtime.editor_gateway = True

    def _add_task(self, title, assignee_id):
        t = models.Task(title=title, user_id=self.owner.id, team_id=self.team.id, project_id=self.project.id, assignee_id=assignee_id)
        self.db.add(t)
        self.db.flush()
        self.db.add(
            models.TaskSubmissionTarget(
                task_id=t.id,
                project_id=self.project.id,
                student_id=assignee_id,
                folder_path=f"assignments/task-{t.id}",
                registered_by=self.owner.id,
            )
        )
        self.db.commit()
        return t

    def _prepare(self, uid, task_id, *, req_id=None, previous=None, session_id=None):
        return self.client.post(
            f"/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{task_id}/work-bases/environment",
            headers=self.headers(uid),
            json={"request_id": req_id or str(uuid4()), "previous_basis_id": previous, "session_id": session_id},
        )

    def test_first_second_third_task_and_different_members_keep_main_intact(self):
        t1 = self.task
        t2 = self._add_task("Task 2", self.member.id)
        t3 = self._add_task("Task 3", self.owner.id)

        main_before = self.git.main_commit()
        r1 = self._prepare("member", t1.id)
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()["basis_id"]

        r2 = self._prepare("member", t2.id)
        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()["basis_id"]

        r3 = self._prepare("owner", t3.id)
        self.assertEqual(r3.status_code, 200)
        b3 = r3.json()["basis_id"]

        # 2件目・3件目のタスク（別担当者含む）の準備でも共有 main は変更されない
        self.assertEqual(self.git.main_commit(), main_before)
        ws1 = self.workspaces.proofs[b1].workspace_id
        ws2 = self.workspaces.proofs[b2].workspace_id
        ws3 = self.workspaces.proofs[b3].workspace_id
        self.assertEqual(len({ws1, ws2, ws3}), 3)
        self.assertIn(f"assignments/task-{t2.id}", self.workspaces.prepared_dirs[ws2])
        self.assertIn(f"assignments/task-{t3.id}", self.workspaces.prepared_dirs[ws3])
        self.assertNotIn(f"assignments/task-{t2.id}/README.md", self.workspaces.snapshots[ws2])
        self.assertNotIn(f"assignments/task-{t3.id}/README.md", self.workspaces.snapshots[ws3])

    def test_rerun_and_concurrent_prepare_requests_do_not_duplicate(self):
        t2 = self._add_task("Task 2", self.member.id)
        self.assertEqual(self._prepare("member", self.task.id).status_code, 200)

        req_id = str(uuid4())
        first = self._prepare("member", t2.id, req_id=req_id)
        self.assertEqual(first.status_code, 200)
        second = self._prepare("member", t2.id, req_id=req_id)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["basis_id"], first.json()["basis_id"])

        third = self._prepare("member", t2.id)
        self.assertEqual(third.status_code, 409)

        t3 = self._add_task("Task 3", self.member.id)
        conc_req = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(self._prepare, "member", t3.id, req_id=conc_req)
            f2 = pool.submit(self._prepare, "member", t3.id, req_id=conc_req)
            res1, res2 = f1.result(), f2.result()
        self.assertIn(200, (res1.status_code, res2.status_code))
        self.assertEqual(self.db.query(models.WorkBasis).filter_by(task_id=t3.id, state="ACTIVE").count(), 1)

    def test_failure_during_prepare_and_unauthorized_are_rejected_without_fake_success(self):
        t2 = self._add_task("Task 2", self.member.id)
        # 権限外ユーザー（owner は t2 担当ではない）からの準備要求は拒否
        denied = self._prepare("owner", t2.id)
        self.assertIn(denied.status_code, (403, 404))

        # 準備途中の失敗は成功扱いせず、PROCESSING（UNKNOWN扱い）を保持する
        self.workspaces.fail_next = True
        req_id = str(uuid4())
        failed = self._prepare("member", self.task.id, req_id=req_id)
        self.assertEqual(failed.status_code, 503)
        self.db.expire_all()
        op = self.db.query(models.WorkEnvironmentOperation).filter_by(request_id=req_id).one()
        self.assertEqual(op.state, "PROCESSING")
        self.assertIsNotNone(op.result_basis_id)

    def test_collection_submit_integrate_and_new_generation_preserve_files(self):
        t2 = self._add_task("Task 2", self.member.id)
        self.assertEqual(self._prepare("member", self.task.id).status_code, 200)
        r2 = self._prepare("member", t2.id)
        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()["basis_id"]

        sid_res = self.client.post(
            f"/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{t2.id}/work-bases/{b2}/editing-sessions",
            headers=self.headers("member"),
            json={},
        )
        self.assertIn(sid_res.status_code, (200, 201), sid_res.text)
        sid = sid_res.json()["session_id"]

        from datetime import datetime
        SubmissionCollection = internal.SubmissionCollection
        GitSnapshotStore = internal.GitSnapshotStore

        folder_t2 = f"assignments/task-{t2.id}"
        self.workspaces.sessions[sid] = (b2, self.workspaces.proofs[b2].workspace_id, 1)
        permit = models.SubmissionPermit(
            id=str(uuid4()), token_digest=uuid4().hex * 2, student_id=self.member.id,
            team_id=self.team.id, project_id=self.project.id, task_id=t2.id, editing_session_id=sid,
            folder_path=folder_t2, purpose="TASK_SUBMISSION",
            created_at=datetime(2020, 1, 1), expires_at=datetime(2090, 1, 1), consumed_at=datetime.utcnow(),
        )
        self.db.add(permit)
        self.db.flush()
        sub_row = models.TaskSubmission(
            id=str(uuid4()), student_id=self.member.id, team_id=self.team.id,
            project_id=self.project.id, task_id=t2.id, request_id=str(uuid4()), editing_session_id=sid,
            permit_id=permit.id, permit_digest=permit.token_digest, folder_path=folder_t2,
            state="PROCESSING", created_at=datetime.utcnow(),
        )
        self.db.add(sub_row)
        self.db.commit()
        basis2 = self.db.get(models.WorkBasis, b2)
        self.service.bind_collection(self.member, basis2.id, sub_row.id)
        target_t2 = SubmissionTarget(self.team.id, self.project.id, t2.id, self.member.id, folder_t2)
        receipt = GitSnapshotStore(self.git.session).save(
            SubmissionCollection(sub_row.id, sub_row.request_id, sid, target_t2),
            lambda: {"answer.txt": ("100644", b"task 2 answer\n")},
            lambda: None,
        )
        sub_row.state = "SUBMITTED"
        sub_row.git_ref = receipt.git_ref
        sub_row.commit_id = receipt.commit_id
        sub_row.file_count = receipt.file_count
        sub_row.total_bytes = receipt.total_bytes
        sub_row.submitted_at = datetime.utcnow()
        self.db.commit()
        sub_id = sub_row.id
        preview = self.client.post(
            f"/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{t2.id}/work-bases/{b2}/preview",
            headers=self.headers("member"),
            json={"submission_id": sub_id, "title": "Task 2 submission"},
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        cr_res = self.client.post(
            f"/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{t2.id}/work-bases/{b2}/change-request",
            headers=self.headers("member"),
            json={
                "submission_id": sub_id,
                "confirmation_id": preview.json()["confirmation_id"],
                "title": "Task 2 submission",
            },
        )
        self.assertEqual(cr_res.status_code, 200, cr_res.text)
        cr_id = cr_res.json()["change_request_id"]
        import app.change_request_integration as integration
        import stage9_git_adapter as portable
        from app.project_storage import get_project_storage
        from app.review_git import ReviewGit

        self.main.app.dependency_overrides[get_project_storage] = lambda: object()
        self.git.project = Path(self.temp.name)
        with patch.object(ReviewGit, "session", side_effect=self.git.session), \
             patch.object(self.git, "new_directory", side_effect=portable.directory), \
             patch.object(integration, "IntegrationJournal", portable.PortableJournal), \
             patch.object(integration, "locked_main", portable.locked_main), \
             patch.object(integration, "sync_main", portable.sync_main):
            app_res = self.client.post(
                f"/api/teams/{self.team.id}/projects/{self.project.id}/change-requests/{cr_id}/approve",
                headers=self.headers("owner"),
                json={},
            )
            self.assertEqual(app_res.status_code, 200, app_res.text)
            int_res = self.client.post(
                f"/api/teams/{self.team.id}/projects/{self.project.id}/change-requests/{cr_id}/integrate",
                headers=self.headers("owner"),
                json={},
            )
            self.assertEqual(int_res.status_code, 200, int_res.text)

        # 統合後の新世代準備で既存ファイルが保持・再現されること
        next_gen = self._prepare("member", t2.id, previous=b2, session_id=sid)
        self.assertEqual(next_gen.status_code, 200)
        b2_new = next_gen.json()["basis_id"]
        ws_id_new = self.workspaces.proofs[b2_new].workspace_id
        self.assertEqual(
            self.workspaces.snapshots[ws_id_new].get(f"assignments/task-{t2.id}/answer.txt"),
            ("100644", b"task 2 answer\n"),
        )


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "Requires non-root Linux filesystem")
class LinuxTargetDirectoryCreationTests(unittest.TestCase):
    def test_empty_target_directory_is_created_without_dirtying_manifest_or_overwriting(self):
        with tempfile.TemporaryDirectory(prefix="tw-init-") as root:
            os.chmod(root, 0o700)
            adapter = LinuxWorkspaces(root, os.geteuid(), os.getegid(), member_id=1, project_id=1)

            # 2件目タスク: main スナップショットに対象フォルダが含まれない
            t2 = SubmissionTarget(1, 1, 2, 1, "assignments/task-2")
            proof = adapter.initialize_from_snapshot(
                t2, "a" * 40, str(uuid4()), {"assignments/task-1/README.md": ("100644", b"# Task 1\n")}
            )
            ws_dir = Path(root) / ("w-" + proof.workspace_id)
            self.assertTrue((ws_dir / "assignments" / "task-2").is_dir())
            self.assertEqual(os.stat(ws_dir / "assignments" / "task-2").st_mode & 0o777, 0o700)
            basis = models.WorkBasis(
                id=proof.basis_id, member_id=1, team_id=1, project_id=1, task_id=2,
                workspace_id=proof.workspace_id, source_generation=1,
                folder_path=t2.folder_path, binding_version=1, base_commit=proof.base_commit,
                policy_version=1, state="ACTIVE",
            )
            # 空ディレクトリは unchanged() を壊さない
            self.assertTrue(adapter.unchanged(basis))

            # 既存ファイルがある場合は内容を保持して上書きしない
            proof2 = adapter.initialize_from_snapshot(
                t2, "b" * 40, str(uuid4()), {"assignments/task-2/existing.txt": ("100644", b"keep me\n")}
            )
            ws_dir2 = Path(root) / ("w-" + proof2.workspace_id)
            self.assertEqual((ws_dir2 / "assignments" / "task-2" / "existing.txt").read_bytes(), b"keep me\n")

            # 通常ファイルと衝突する場合は fail-closed で拒否し、証拠ファイルを作らない
            bad_basis = str(uuid4())
            with self.assertRaises(NotADirectoryError):
                adapter.initialize_from_snapshot(
                    t2, "c" * 40, bad_basis, {"assignments/task-2": ("100644", b"regular file\n")}
                )

            # パストラバーサルや不正フォルダパスは拒否
            for bad_path in ("../escape", "assignments/../task-2", ".git/hooks", "/abs/path"):
                with self.subTest(bad_path=bad_path):
                    with self.assertRaises(Exception):
                        bad_target = SubmissionTarget(1, 1, 2, 1, bad_path)
                        adapter.initialize_from_snapshot(bad_target, "d" * 40, str(uuid4()), {})
