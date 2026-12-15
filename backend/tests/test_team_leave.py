"""Scoped leave and invitation races. PROJECT_TEST_DATABASE_URL is optional and synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import importlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from test_projects import close_test_engine, database, models, test_engine
from app.authentication import verify_firebase_token


class TeamLeaveTests(unittest.TestCase):
    def setUp(self):
        url = os.environ.get("PROJECT_TEST_DATABASE_URL")
        if url and not (make_url(url).get_backend_name() == "postgresql"
                        and make_url(url).database.startswith("team_leave_synthetic_")):
            self.fail("Dedicated synthetic team-leave database required")
        self.engine = test_engine()
        self.addCleanup(close_test_engine, self.engine)
        if self.engine.dialect.name == "postgresql":
            # 空の合成schemaでのみ、008の失効triggerと020の実際のDDLを通す。
            introduced = {"work_workspace_revisions", "work_review_previews", "work_collection_diagnostics",
                          "team_leave_operations", "team_cleanup_assets"}
            tables = [t for t in models.Base.metadata.sorted_tables if t.name not in introduced]
            with self.engine.begin() as conn:
                models.Base.metadata.create_all(conn, tables=tables)
                conn.exec_driver_sql("ALTER TABLE teams DROP COLUMN deleting")
                for name in ("008_task_review_api.sql", "020_team_leave_cleanup.sql"):
                    script = (Path(__file__).parents[1] / "migrations" / name).read_text("utf-8")
                    body = script.split("BEGIN;", 1)[1].rsplit("COMMIT;", 1)[0]
                    conn.exec_driver_sql(body)
        else:
            models.Base.metadata.create_all(self.engine)
        with patch.object(database, "engine", self.engine):
            routes = importlib.import_module("app.application_routes")

        def get_session():
            with Session(self.engine) as db:
                yield db

        self.app = routes.app
        previous = self.app.dependency_overrides.copy()
        self.addCleanup(setattr, self.app, "dependency_overrides", previous)
        self.app.dependency_overrides[database.get_db] = get_session
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        with Session(self.engine) as db, db.begin():
            for i in [1, 2, 3]:
                db.add(models.User(id=i, firebase_uid=f"actor{i}", name=f"member{i}", email=f"user{i}@example.invalid"))
            db.flush()
            for i in [1, 2]:
                db.add(models.Team(id=i, name=f"T{i}", invite_code=f"invite{i}", created_by=1))
            db.flush()
            for team_id, user_id, role in [(1, 1, "owner"), (1, 2, "member"), (2, 2, "owner")]:
                db.add(models.TeamMember(team_id=team_id, user_id=user_id, role=role))
            for i in [1, 2]:
                db.add(models.Project(id=i, name=f"P{i}", team_id=i, created_by=1))
            db.flush()
            for i in [1, 2]:
                db.add(models.Task(id=i, title="task", team_id=i, project_id=i, user_id=2, assignee_id=2))

        # 共有TestClientでも本人情報をリクエストごとに分離する。
        from fastapi import Header, HTTPException
        def synthetic_identity(x_fixture_actor: int | None = Header(default=None)):
            if x_fixture_actor not in (1, 2, 3):
                raise HTTPException(401)
            return {"uid": f"actor{x_fixture_actor}"}
        self.app.dependency_overrides[verify_firebase_token] = synthetic_identity

    def call(self, action, user, team=1, body=None):
        path = f"/api/teams/{team}/{action}" if action != "join" else "/api/teams/join"
        return self.client.request("GET" if action == "leave-preview" else "POST", path, json=body,
                                   headers={"X-Fixture-Actor": str(user)})

    def request(self, confirm=False, successor=None):
        return dict(operation_id=str(uuid4()), confirm_delete=confirm, successor_id=successor)

    def test_authorization_and_handoff(self):
        self.assertEqual(self.call("leave-preview", 0).status_code, 401)
        self.assertEqual(self.call("leave-preview", 3).status_code, 403)
        preview = self.call("leave-preview", 1).json()
        self.assertTrue(preview["is_owner"])
        self.assertEqual(preview["successors"], [{"user_id": 2, "name": "member2"}])
        for invalid in [self.request(), self.request(successor=3), self.request(True, 2)]:
            self.assertEqual(self.call("leave", 1, body=invalid).status_code, 409)
        with Session(self.engine) as db, db.begin():
            db.add(models.WorkBasis(id=str(uuid4()), workspace_id=str(uuid4()), source_generation=1,
                                    member_id=2, team_id=1, project_id=1, task_id=1, folder_path="x",
                                    binding_version="initial", base_commit="0"*40, policy_version=1,
                                    state="ACTIVE", created_at=datetime.utcnow()))
        self.assertEqual(self.call("leave", 1, body=self.request(successor=2)).status_code, 200)
        with Session(self.engine) as db:
            self.assertEqual(db.query(models.TeamMember).filter_by(team_id=1).one().role, "owner")
            self.assertEqual(db.get(models.Team, 1).created_by, 1)
            if self.engine.dialect.name == "postgresql":
                self.assertEqual(db.query(models.WorkBasis).filter_by(team_id=1, member_id=2).one().state, "REVOKED")
        self.assertEqual(self.call("leave-preview", 1).status_code, 403)

    def test_leave_preserves_closed_editor_and_allows_other_members_to_leave(self):
        operation_id, workspace, basis = (str(uuid4()) for _ in range(3))
        now = datetime.utcnow()
        with Session(self.engine) as db, db.begin():
            db.add(models.WorkBasis(id=basis, workspace_id=workspace, source_generation=1,
                                    member_id=2, team_id=1, project_id=1, task_id=1,
                                    folder_path="assignments/task-1", binding_version="initial",
                                    base_commit="a"*40, policy_version=1, state="ACTIVE", created_at=now))
            db.flush()
            db.add(models.WorkWorkspaceProvisioning(workspace_id=workspace, basis_id=basis,
                member_id=2, team_id=1, project_id=1, task_id=1, source_generation=1,
                state="READY", created_at=now, updated_at=now))
            db.flush()
            db.add(models.WorkEditorAvailability(operation_id=operation_id, workspace_id=workspace,
                basis_id=basis, generation=1, request_id=str(uuid4()), container_id="b"*64,
                files="c"*64, state="SUSPENDED"))

        self.assertEqual(self.call("leave", 2, body=self.request()).status_code, 409)
        self.assertEqual(self.call("leave", 1, body=self.request(successor=2)).status_code, 200)
        self.assertEqual(self.call("leave", 2, team=2, body=self.request(True)).status_code, 200)
        last_leave = self.request(True)
        self.assertEqual(self.call("leave", 2, body=last_leave).status_code, 409)
        with Session(self.engine) as db, db.begin():
            self.assertFalse(db.get(models.Team, 1).deleting)
            self.assertIsNone(db.get(models.TeamLeaveOperation, last_leave["operation_id"]))
            self.assertEqual(db.get(models.WorkWorkspaceProvisioning, workspace).state, "READY")
            db.get(models.WorkEditorAvailability, operation_id).state = "RESUMED"
        self.assertEqual(self.call("leave", 2, body=last_leave).status_code, 200)

    def test_scoped_revocation_and_history(self):
        now = datetime.utcnow()
        with Session(self.engine) as db, db.begin():
            for i in [1, 2]:
                basis = models.WorkBasis(id=str(uuid4()), workspace_id=str(uuid4()), source_generation=1,
                                         member_id=2, team_id=i, project_id=i, task_id=i, folder_path="x",
                                         binding_version="initial", base_commit="0"*40, policy_version=1,
                                         state="ACTIVE", created_at=now)
                db.add(basis)
                db.flush()
                session = models.WorkEditingSession(id=str(uuid4()), basis_id=basis.id, member_id=2,
                                                    expires_at=now+timedelta(hours=1))
                db.add(session)
                db.flush()
                db.add(models.WorkEditorAccess(token_digest=str(i)*64, workspace_id=basis.workspace_id,
                                               session_id=session.id, expires_at=session.expires_at))
                db.add(models.ChatMessage(project_id=i, user_id=2, message="history"))
        self.assertEqual(self.call("leave", 2, body=self.request()).status_code, 200)
        with Session(self.engine) as db:
            self.assertIsNone(db.get(models.Task, 1).assignee_id)
            self.assertEqual(db.get(models.Task, 1).user_id, 2)
            self.assertEqual(db.get(models.Task, 2).assignee_id, 2)
            self.assertEqual(db.query(models.ChatMessage).count(), 2)
            for i in [1, 2]:
                basis = db.query(models.WorkBasis).filter_by(team_id=i).one()
                session = db.query(models.WorkEditingSession).filter_by(basis_id=basis.id).one()
                self.assertEqual(basis.state, "REVOKED" if i==1 else "ACTIVE")
                self.assertEqual(session.revoked_at is None, i==2)
                self.assertEqual(db.get(models.WorkEditorAccess, str(i)*64) is not None, i==2)

    def test_replay_after_rejoin_and_changed_input(self):
        req = self.request()
        result = self.call("leave", 2, body=req)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.call("join", 2, body={"invite_code":"invite1"}).status_code, 200)
        self.assertEqual(self.call("leave", 2, body=req).json(), result.json())
        self.assertEqual(self.call("leave-preview", 2).status_code, 200)
        self.assertEqual(self.call("leave", 1, body=req).status_code, 409)
        self.assertEqual(self.call("leave", 2, body=dict(req, confirm_delete=True)).status_code, 409)

    def test_confirmed_suspension_permits_last_member_cleanup(self):
        workspace, basis, request = (str(uuid4()) for _ in range(3))
        now = datetime.utcnow()
        with Session(self.engine) as db, db.begin():
            db.add(models.WorkBasis(id=basis, workspace_id=workspace, source_generation=1,
                member_id=2, team_id=2, project_id=2, task_id=2, folder_path="assignments/task-2",
                binding_version="initial", base_commit="a"*40, policy_version=1, state="ACTIVE", created_at=now))
            db.flush()
            db.add(models.WorkWorkspaceRevision(workspace_id=workspace, generation=1))
            db.add(models.WorkEnvironmentOperation(id=str(uuid4()), request_id=request, member_id=2,
                team_id=2, project_id=2, task_id=2, result_basis_id=basis, state="CONFIRMED"))
            db.add(models.WorkWorkspaceProvisioning(workspace_id=workspace, basis_id=basis,
                member_id=2, team_id=2, project_id=2, task_id=2, source_generation=1,
                state="READY", reservation_held=False, created_at=now, updated_at=now))
            db.flush()
            db.add(models.WorkEditorAvailability(operation_id=str(uuid4()), workspace_id=workspace,
                basis_id=basis, generation=1, request_id=request, container_id="b"*64,
                files="c"*64, state="SUSPENDED", release_on_suspend=True))
        self.assertEqual(self.call("leave", 2, team=2, body=self.request(True)).status_code, 200)
        with Session(self.engine) as db:
            self.assertTrue(db.get(models.Team, 2).deleting)
            self.assertFalse(db.get(models.WorkWorkspaceProvisioning, workspace).reservation_held)

    def test_last_member_needs_confirmation_and_closes_invite(self):
        self.assertEqual(self.call("leave", 2, team=2, body=self.request()).status_code, 409)
        req = self.request(confirm=True)
        self.assertEqual(self.call("leave", 2, team=2, body=req).json(), {"team_id":2,"deletion_pending":True})
        self.assertEqual(self.call("join", 3, body={"invite_code":"invite2"}).status_code, 404)
        self.assertEqual(self.call("leave", 2, team=2, body=req).status_code, 200)
        with Session(self.engine) as db:
            self.assertTrue(db.get(models.Team, 2).deleting)
            self.assertEqual(db.query(models.TeamMember).filter_by(team_id=2).count(), 0)
            self.assertEqual(db.query(models.TeamLeaveOperation).count(), 1)

    def test_last_leave_replay_after_physical_deletion(self):
        from app.team_cleanup import process_cleanup

        request = self.request(confirm=True)
        first = self.call("leave", 2, team=2, body=request)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), {"team_id": 2, "deletion_pending": True})
        storage = Mock()
        storage.cleanup_project.return_value = {"fixture": True}
        with Session(self.engine) as db:
            for _ in range(4):
                self.assertTrue(process_cleanup(db, storage=storage))
            self.assertIsNone(db.get(models.Team, 2))
            self.assertFalse(db.get(models.TeamLeaveOperation, request["operation_id"]).deletion_pending)
        replay = self.call("leave", 2, team=2, body=request)
        self.assertEqual((replay.status_code, replay.json()), (first.status_code, first.json()))
        self.assertEqual(self.call("leave", 2, team=2, body=dict(request, confirm_delete=False)).status_code, 409)

    @unittest.skipUnless(os.name == "posix" and Path("/proc/self/fdinfo").is_dir(), "Linux Git storage required")
    def test_resume_project_cleanup_with_registered_basis_journal(self):
        from app.project_storage import ProjectStorage
        from app.task_review import TaskReviewGit, TaskReviewService
        from app.team_cleanup import process_cleanup

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        storage = ProjectStorage(directory.name)
        storage.initialize(1)
        storage.initialize(2)
        basis_id, workspace_id, request_id = (str(uuid4()) for _ in range(3))
        stamp = datetime.utcnow()
        scope = dict(team_id=2, project_id=2, task_id=2, member_id=2)
        with TaskReviewGit(storage).session(2) as git:
            basis = models.WorkBasis(id=basis_id, workspace_id=workspace_id, source_generation=1,
                folder_path="assignments/task-2", binding_version="synthetic", base_commit=git.main_commit(),
                policy_version=1, state="ACTIVE", created_at=stamp, **scope)
            git.pin_basis(basis.id, basis.base_commit)
            git.journal_create(basis.id, "basis", TaskReviewService._basis_record(basis))
        with Session(self.engine) as db, db.begin():
            db.add(basis)
            db.add(models.WorkWorkspaceRevision(workspace_id=workspace_id, generation=1))
            db.add(models.WorkWorkspaceProvisioning(workspace_id=workspace_id, basis_id=basis_id,
                source_generation=1, state="READY", created_at=stamp, updated_at=stamp, **scope))
            db.add(models.WorkEnvironmentOperation(id=str(uuid4()), request_id=request_id,
                result_basis_id=basis_id, state="CONFIRMED", **scope))
        request = self.request(confirm=True)
        self.assertEqual(self.call("leave", 2, team=2, body=request).status_code, 200)
        with Session(self.engine) as db:
            self.assertTrue(process_cleanup(db, storage=storage))
            rows = db.query(models.TeamCleanupAsset).filter_by(operation_id=request["operation_id"]).all()
            workspace = next(row for row in rows if row.kind == "workspace")
            project = next(row for row in rows if row.kind == "project")
            self.assertEqual(project.state, "NEW")
            self.assertEqual(workspace.binding["request_id"], request_id)
            # Synthetic representation of an existing verified workspace cleanup receipt.
            workspace.state = "DONE"
            db.commit()
            for expected in ("PREPARED", "DONE"):
                self.assertTrue(process_cleanup(db, storage=storage))
                self.assertEqual(db.get(models.TeamCleanupAsset, project.id).state, expected)
                self.assertIsNotNone(db.get(models.WorkWorkspaceProvisioning, workspace_id))
            self.assertTrue(process_cleanup(db, storage=storage))
            self.assertIsNone(db.get(models.WorkWorkspaceProvisioning, workspace_id))
            self.assertIsNone(db.get(models.Team, 2))
            self.assertIsNotNone(db.get(models.Team, 1))
            self.assertFalse(db.get(models.TeamLeaveOperation, request["operation_id"]).deletion_pending)
            self.assertFalse(process_cleanup(db, storage=storage))
        self.assertEqual(storage.status(1)["repository_state"], "ready")
        self.assertEqual(storage.status(2)["repository_state"], "missing")

    def race(self, first, second):
        if self.engine.dialect.name != "postgresql":
            self.skipTest("Dedicated synthetic PostgreSQL required for row lock test")
        start = Barrier(2)
        def invoke(action):
            start.wait(5)
            return action().status_code
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(invoke, action) for action in (first,second)]
            return [call.result(timeout=10) for call in calls]

    def test_postgres_two_departures(self):
        codes = self.race(lambda:self.call("leave", 1, body=self.request(successor=2)),
                          lambda:self.call("leave", 2, body=self.request()))
        self.assertCountEqual(codes, [200, 409])
        with Session(self.engine) as db:
            self.assertEqual(db.query(models.TeamMember).filter_by(team_id=1).one().role, "owner")

    def test_postgres_last_departure_and_invitation(self):
        codes = self.race(lambda:self.call("leave", 2, team=2, body=self.request(True)),
                          lambda:self.call("join", 3, body={"invite_code":"invite2"}))
        self.assertIn(codes, ([200,404],[409,200]))
        with Session(self.engine) as db:
            self.assertEqual(db.get(models.Team,2).deleting,codes[0]==200)
            self.assertEqual(db.query(models.TeamMember).filter_by(team_id=2).count(),0 if codes[0]==200 else 2)

    def test_postgres_duplicate_operations(self):
        req = self.request()
        self.assertEqual(self.race(lambda:self.call("leave",2,body=req),lambda:self.call("leave",2,body=req)),[200,200])
        with Session(self.engine) as db:
            self.assertEqual(db.query(models.TeamLeaveOperation).count(),1)
