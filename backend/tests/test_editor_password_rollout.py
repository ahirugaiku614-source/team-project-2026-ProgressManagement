"""既存Editorの照合は配備、資格情報の取得、セッションの変更を行わない。"""
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from app import models
from app.editor_password_rollout import inspect_ready
from app.provisioner_rpc import ProvisionedRuntime
from app.provisioning_jobs import process_one
import test_provisioning_jobs as fixtures


class RolloutTests(TestCase):
    fixture = fixtures.DurableJobsTests
    setUpClass = fixture.__dict__["setUpClass"]
    tearDownClass = fixture.__dict__["tearDownClass"]
    tearDown = fixture.tearDown
    headers = staticmethod(fixture.headers)
    decode_token = staticmethod(fixture.decode_token)
    register = fixture.register
    capture = fixture.capture
    start = fixture.start
    request = fixture.request
    prepared = fixture.prepared
    preview = fixture.preview
    open_session = fixture.open_session
    _fixture_setup = fixture._fixture_setup

    def setUp(self):
        self.fixture.setUp(self)
        row = self.fixture.admit(self)
        self.assertTrue(process_one(self.provisioner, self.db))
        self.db.refresh(row)
        op = self.db.query(models.WorkEnvironmentOperation).filter_by(result_basis_id=row.basis_id).one()
        self.args = (row.workspace_id, row.basis_id, row.source_generation, op.request_id)
        self.lookup = Mock(spec=["lookup"])
        self.lookup.lookup.return_value = ProvisionedRuntime(row.editor_upstream, row.collector_endpoint, row.container_name)
        self.row = row

    def test_lookup_match_does_not_grant_permission_or_claim_file_preservation(self):
        first = inspect_ready(self.db, *self.args, self.lookup)
        self.assertTrue(first["lookup_matches"])
        self.assertEqual(len(first["db_binding_sha256"]), 64)
        self.assertIn("EXISTING_EDITOR_ROUTE_ISOLATION_UNVERIFIED", first["blockers"])
        self.assertIn("RUNTIME_QUIESCENCE_UNVERIFIED", first["blockers"])
        self.assertIn("SAVED_FILES_UNVERIFIED", first["blockers"])
        self.assertEqual(first, inspect_ready(self.db, *self.args, self.lookup))
        self.assertFalse(self.db.dirty)

    def test_unknown_mismatch_and_revocation_reject_before_rpc(self):
        for args, reason in [
            ((self.args[0], str(uuid4()), *self.args[2:]), "BINDING_MISMATCH"),
            ((self.args[0], self.args[1], 99, self.args[3]), "BINDING_MISMATCH"),
            ((*self.args[:3], str(uuid4())), "PROVENANCE_MISMATCH"),
        ]:
            self.assertIn(reason, inspect_ready(self.db, *args, self.lookup)["blockers"])
        self.row.state = "PROVISIONING"
        self.row.failure_code = "PROVISIONING_RESULT_UNKNOWN"
        self.db.commit()
        self.assertIn("EDITOR_NOT_READY", inspect_ready(self.db, *self.args, self.lookup)["blockers"])
        self.row.state, self.row.failure_code = "READY", None
        self.db.get(models.Task, self.row.task_id).assignee_id = None
        self.db.commit()
        # 担当解除の既存triggerが先に作業基準を失効させる。
        self.assertIn("BINDING_MISMATCH", inspect_ready(self.db, *self.args, self.lookup)["blockers"])
        self.lookup.lookup.assert_not_called()

    def test_active_session_and_missing_evidence_are_reported_without_revoking(self):
        session = models.WorkEditingSession(id=str(uuid4()), member_id=self.row.member_id,
            basis_id=self.row.basis_id, expires_at=datetime.utcnow() + timedelta(minutes=5))
        self.db.add(session)
        self.db.commit()
        report = inspect_ready(self.db, *self.args)
        self.assertGreater(report["active_sessions"], 0)
        self.assertIn("ACTIVE_EDITING_SESSION", report["blockers"])
        self.assertIn("SIGNED_LOOKUP_UNVERIFIED", report["blockers"])
        self.assertIsNone(session.revoked_at)
