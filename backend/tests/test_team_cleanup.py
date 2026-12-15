"""Synthetic database and signed-driver stand-in. No Docker or live storage."""
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
import unittest
from unittest.mock import Mock

from sqlalchemy.orm import Session
from test_projects import test_engine, close_test_engine, models as m
from app.team_cleanup import process_cleanup


class TeamCleanupTests(unittest.TestCase):
    def setUp(self):
        self.engine = test_engine()
        self.addCleanup(close_test_engine, self.engine)
        m.Base.metadata.create_all(self.engine)
        self.op = str(uuid4())
        self.db = Session(self.engine)
        self.addCleanup(self.db.close)
        self.db.add(m.User(id=1, firebase_uid="actor", email="actor@example.invalid"))
        self.db.flush()
        for i in (1, 2):
            self.db.add(m.Team(id=i, name=str(i), invite_code=str(i), deleting=(i == 1)))
        self.db.flush()
        for i in (1, 2):
            self.db.add(m.Project(id=i, team_id=i, name=str(i), created_by=1))
        self.db.flush()
        for i in (1, 2):
            self.db.add(m.ChatMessage(project_id=i, user_id=1, message="fixture"))
        self.db.add(m.CodeFile(user_id=1, name="personal", language="text", content="keep"))
        self.db.add(m.EditorPasswordAccount(user_id=1, version=1, verifier=b"fixture"))
        self.db.flush()
        self.db.add(m.EditorPasswordSlot(id=str(uuid4()), user_id=1, version=1,
                                         state="AVAILABLE", ciphertext=b"fixture"))
        self.db.add(m.TeamLeaveOperation(operation_id=self.op, user_id=1, team_id=1,
                                         confirm_delete=True, deletion_pending=True))
        self.db.commit()
        self.storage = Mock()
        self.storage.cleanup_project.return_value = {"synthetic": True}

    def step(self, provisioner=None):
        return process_cleanup(self.db, provisioner, self.storage)

    def workspace(self, state):
        now = datetime.utcnow()
        b = m.WorkBasis(id=str(uuid4()), workspace_id=str(uuid4()), member_id=1,
                        team_id=1, project_id=1, task_id=1, source_generation=1,
                        folder_path="assignments/task-1", binding_version="v1", base_commit="f"*40,
                        policy_version=1, state="REVOKED", created_at=now)
        self.db.add(b)
        self.db.add(m.WorkWorkspaceRevision(workspace_id=b.workspace_id, generation=1))
        self.db.flush()
        self.db.add(m.WorkWorkspaceProvisioning(workspace_id=b.workspace_id, basis_id=b.id,
                    member_id=1, team_id=1, project_id=1, task_id=1, source_generation=1, state=state,
                    created_at=now, updated_at=now, failure_code="PROVISIONING_RESULT_UNKNOWN"
                    if state == "PROVISIONING" else None))
        self.db.add(m.WorkEnvironmentOperation(id=str(uuid4()), request_id=str(uuid4()), member_id=1,
                    team_id=1, project_id=1, task_id=1, result_basis_id=b.id, state="CONFIRMED"))
        self.db.commit()

    def test_final_delete_preserves_other_team_and_personal_assets(self):
        while self.step():
            pass
        self.assertIsNone(self.db.get(m.Team, 1))
        self.assertIsNotNone(self.db.get(m.Team, 2))
        self.assertEqual([r.project_id for r in self.db.query(m.ChatMessage)], [2])
        self.assertEqual(self.db.query(m.CodeFile).one().content, "keep")
        self.assertEqual(self.db.query(m.EditorPasswordSlot).one().state, "AVAILABLE")
        self.assertIsNotNone(self.db.get(m.User, 1))
        self.assertFalse(self.db.get(m.TeamLeaveOperation, self.op).deletion_pending)
        self.assertEqual(self.db.query(m.TeamCleanupAsset).count(), 0)
        self.assertEqual([c.args[0] for c in self.storage.cleanup_project.call_args_list], [1,1])

    def test_unknown_holds_team_evidence_and_capacity(self):
        self.workspace("PROVISIONING")
        self.assertFalse(self.step())
        self.assertEqual(self.db.query(m.WorkWorkspaceProvisioning).one().failure_code,
                         "PROVISIONING_RESULT_UNKNOWN")
        self.assertTrue(self.db.get(m.TeamLeaveOperation, self.op).deletion_pending)
        self.storage.cleanup_project.assert_not_called()

    def test_changed_generation_preserves_assets(self):
        self.workspace('READY')
        self.db.query(m.WorkWorkspaceRevision).one().generation = 2
        self.db.commit()
        self.assertFalse(self.step())
        self.storage.cleanup_project.assert_not_called()
        self.assertEqual(self.db.query(m.TeamCleanupAsset).count(), 0)

    def test_cleanup_readiness_bound_to_last_leave_even_after_access_revocation(self):
        from app.team_cleanup import CleanupPending, cleanup_readiness_basis
        self.workspace('READY')
        self.assertTrue(self.step())
        asset = self.db.query(m.TeamCleanupAsset).filter_by(kind='workspace').one()
        row = self.db.query(m.WorkWorkspaceProvisioning).one()
        request = asset.binding['request_id']
        self.assertEqual(cleanup_readiness_basis(self.db, row, asset.id, request).state, 'REVOKED')
        with self.assertRaises(CleanupPending):
            cleanup_readiness_basis(self.db, row, asset.id, str(uuid4()))
        self.db.get(m.Team, row.team_id).deleting = False
        with self.assertRaises(CleanupPending):
            cleanup_readiness_basis(self.db, row, asset.id, request)

    def test_confirmed_suspension_can_be_deleted_without_reacquiring(self):
        self.workspace('READY')
        row = self.db.query(m.WorkWorkspaceProvisioning).one()
        row.reservation_held = False
        pins = dict(operation_id=str(uuid4()), container_id='a'*64, files='b'*64)
        op = m.WorkEditorAvailability(**pins, workspace_id=row.workspace_id, basis_id=row.basis_id,
            request_id=self.db.query(m.WorkEnvironmentOperation).one().request_id,
            generation=1, release_on_suspend=True, state='SUSPENDED')
        self.db.add(op)
        self.db.commit()
        driver = Mock()
        driver.team_cleanup.side_effect = [
            {'state':'PREPARED', 'pins':{'editor_id':pins['container_id']}}, {'state':'COMPLETE'}]
        provisioner = SimpleNamespace(driver=driver, _build_spec=lambda b: b)
        for _ in range(8):
            if not self.step(provisioner):
                break
        self.assertIsNone(self.db.get(m.Team, 1))
        self.assertEqual(self.db.query(m.WorkWorkspaceProvisioning).count(), 0)
        self.assertEqual(self.db.query(m.WorkEditorAvailability).count(), 0)
        calls = driver.team_cleanup.call_args_list
        self.assertEqual([c.args[3] for c in calls], ['INSPECT','APPLY'])
        self.assertTrue(all(c.kwargs['suspension'] == pins for c in calls))
        driver.editor_availability.assert_not_called()

    def test_unconfirmed_availability_cannot_enter_cleanup(self):
        self.workspace('READY')
        row = self.db.query(m.WorkWorkspaceProvisioning).one()
        op = m.WorkEditorAvailability(operation_id=str(uuid4()), workspace_id=row.workspace_id,
            basis_id=row.basis_id, request_id=self.db.query(m.WorkEnvironmentOperation).one().request_id,
            generation=1, container_id='a'*64, files='b'*64)
        self.db.add(op)
        for state in ('SUSPENDING','RESUMING'):
            op.state = state
            self.db.commit()
            self.assertFalse(self.step())
            self.assertEqual(self.db.query(m.TeamCleanupAsset).count(), 0)

    def test_lost_response_queries_same_operation_before_finalizing(self):
        self.workspace("READY")
        driver = Mock()
        driver.team_cleanup.side_effect = [
            {"state":"PREPARED","pins":{"synthetic":True}}, TimeoutError(),
            {"state":"UNKNOWN","pins":{"synthetic":True}}, {"state":"COMPLETE","pins":{"synthetic":True}}]
        provisioner = SimpleNamespace(driver=driver, _build_spec=lambda b: b)
        self.step(provisioner)
        self.step(provisioner)
        with self.assertRaises(TimeoutError):
            self.step(provisioner)
        self.db.close()
        self.assertFalse(self.step(provisioner))
        self.assertEqual(self.db.query(m.WorkWorkspaceProvisioning).one().state,"READY")
        while self.step(provisioner):
            pass
        calls = [c.args for c in driver.team_cleanup.call_args_list]
        self.assertEqual([args[3] for args in calls], ["INSPECT","APPLY","STATUS","STATUS"])
        self.assertEqual(len({args[2] for args in calls}),1)
        self.assertIsNone(self.db.get(m.Team, 1))
