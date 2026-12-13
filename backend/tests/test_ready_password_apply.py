
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4
import os


from sqlalchemy import select
from app import models
from app.editor_password_store import allocate, configure, deployment_version, mark_applied
from app.provisioner_rpc import ProvisionedRuntime
from app.ready_password_apply import run, RolloutBlocked

from app.task_review_api import require_current_editor_password,PublicError
import test_editor_password_rollout as fixtures


class ManagedRolloutTests(TestCase):
    fixture=fixtures.RolloutTests.fixture
    setUpClass=fixture.__dict__["setUpClass"]
    tearDownClass=fixture.__dict__["tearDownClass"]
    tearDown=fixture.tearDown
    headers=staticmethod(fixture.headers)
    decode_token=staticmethod(fixture.decode_token)
    register=fixture.register
    capture=fixture.capture
    start=fixture.start
    request=fixture.request
    prepared=fixture.prepared
    preview=fixture.preview
    open_session=fixture.open_session
    _fixture_setup=fixture._fixture_setup

    def setUp(self):
        fixtures.RolloutTests.setUp(self)
        w,b,g,r=self.args
        self.key=os.urandom(32)
        actor=self.row.member_id
        configure(self.db,actor,'synthetic-before',0,'initialize',self.key)
        allocate(self.db,actor,w,g,r,self.key)
        mark_applied(self.db,actor,w,g,r,1)
        configure(self.db,actor,'synthetic-after',1,'reset',self.key)
        self.db.commit()
        self.flags=SimpleNamespace(workspace=w,basis=b,generation=g,request=r,operation_id=str(uuid4()),
            container_id='a'*64,quiescent=True,files='f'*64)
        self.driver=Mock()
        self.driver.lookup.return_value=ProvisionedRuntime(self.row.editor_upstream,
            self.row.collector_endpoint,self.row.container_name)
        self.driver.password_rollout.side_effect=lambda op,spec,p: {
            'files':self.flags.files,'state':'VERIFIED','container_id':p['container_id']}
        self.flags.binding=self.action("inspect")["binding"]

    def action(self,mode):
        reply=run(self.db,self.driver,mode,self.flags,self.key)
        self.db.commit()
        return reply

    def test_lost_reply_and_same_operation_recovery(self):
        self.assertEqual(self.action("reserve")["state"],"RESERVED")
        self.assertEqual(self.action("reserve")["state"],"RESERVED")
        self.assertEqual(self.db.query(models.EditorPasswordSlot).filter_by(state="AVAILABLE").count(),2)
        verified=self.driver.password_rollout.side_effect
        self.driver.password_rollout.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            self.action("apply")
        self.db.rollback()
        with self.assertRaises(PublicError):
            require_current_editor_password(self.db,self.flags.workspace,1)
        self.driver.password_rollout.side_effect=verified
        self.assertEqual(self.action("apply")["state"],"APPLIED")
        self.assertEqual(self.action("status")["state"],"APPLIED")
        slot=self.db.scalar(select(models.EditorPasswordSlot).filter_by(workspace_id=self.flags.workspace))
        self.assertEqual((slot.version,deployment_version(self.db,slot)),(2,1))
        self.assertIsNone(require_current_editor_password(self.db,self.flags.workspace,1))
        self.assertEqual(self.driver.lookup.call_args.args[0].credential.version,1)

    def prepare_stop(self):
        self.action("reserve")
        self.action("apply")
        self.flags.credential_version = 2

    def test_stop_revokes_only_target_and_preserves_evidence(self):
        from datetime import datetime, timedelta
        self.prepare_stop()
        member = self.row.member_id
        workspace, basis, generation, request = self.args
        other = str(uuid4())
        other_request = str(uuid4())
        allocate(self.db, member, other, generation, other_request, self.key)
        mark_applied(self.db, member, other, generation, other_request, 2)
        session = models.WorkEditingSession(id=str(uuid4()), member_id=member, basis_id=basis,
                                            expires_at=datetime.utcnow() + timedelta(minutes=5))
        self.db.add(session)
        self.db.commit()
        slots = self.db.query(models.EditorPasswordSlot).filter_by(user_id=member)
        hashes = {s.id: s.ciphertext for s in slots}
        op = self.db.get(models.EditorPasswordRollout, self.flags.operation_id)
        evidence = (op.state, op.binding, op.files, op.container_id, op.target_version)
        self.driver.reset_mock()
        self.assertEqual(self.action("stop")["state"], "STOPPED")
        self.db.refresh(session)
        revoked = session.revoked_at
        self.assertIsNotNone(revoked)
        stopped = op.stopped_at
        self.assertEqual(self.action("stop")["state"], "STOPPED")
        self.assertEqual(self.action("status")["state"], "STOPPED")
        mark_applied(self.db, member, workspace, generation, request, 2)
        self.db.commit()
        self.db.refresh(session)
        self.assertEqual((revoked, stopped), (session.revoked_at, op.stopped_at))
        self.assertEqual(hashes, {s.id: s.ciphertext for s in slots})
        self.assertEqual(evidence, (op.state, op.binding, op.files, op.container_id, op.target_version))
        with self.assertRaises(PublicError):
            require_current_editor_password(self.db, workspace, generation)
        require_current_editor_password(self.db, other, generation)
        self.assertEqual(self.driver.mock_calls, [])

    def test_stop_requires_exact_operation_workspace_generation_and_version(self):
        self.prepare_stop()
        for field, wrong in (("operation_id", str(uuid4())), ("workspace", str(uuid4())),
                             ("generation", 7), ("credential_version", 1)):
            with self.subTest(field=field):
                previous = getattr(self.flags, field)
                setattr(self.flags, field, wrong)
                with self.assertRaises(RolloutBlocked):
                    self.action("stop")
                self.db.rollback()
                setattr(self.flags, field, previous)
                self.assertEqual(self.action("status")["state"], "APPLIED")
                require_current_editor_password(self.db, self.flags.workspace, self.flags.generation)

    def test_other_id_cannot_consume_another_slot(self):
        self.action("reserve")
        self.flags.operation_id=str(uuid4())
        with self.assertRaisesRegex(RolloutBlocked,"ORIGINAL_ROLLOUT"):
            self.action("reserve")
        self.db.rollback()
        self.assertEqual(self.db.query(models.EditorPasswordSlot).filter_by(state="AVAILABLE").count(),2)

    def test_files_and_operator_confirmation_required(self):
        self.flags.quiescent=False
        with self.assertRaisesRegex(RolloutBlocked,"EVIDENCE"):
            self.action("reserve")
        self.db.rollback()
        self.flags.quiescent=True
        self.flags.files="e"*64
        self.driver.password_rollout.side_effect=lambda *args:{"files":"f"*64}
        with self.assertRaisesRegex(RolloutBlocked,"EVIDENCE"):
            self.action("reserve")

    def test_status_available_when_editor_offline(self):
        self.action("reserve")
        self.driver.lookup.side_effect=TimeoutError()
        self.driver.password_rollout.side_effect=lambda *args:{"state":"RESTART_REQUESTED"}
        self.assertEqual(self.action("status")["state"],"RESTART_REQUESTED")

    def test_further_reset_prevents_stale_apply(self):
        self.action("reserve")
        configure(self.db,self.row.member_id,'synthetic-third',2,'reset',self.key)
        self.db.commit()
        with self.assertRaisesRegex(RolloutBlocked,"RESERVATION_MISMATCH"):
            self.action("apply")
        self.db.rollback()
        with self.assertRaises(PublicError):
            require_current_editor_password(self.db,self.flags.workspace,1)
