"""実製品の永続受付・状態照会・再起動契約を隔離SQLiteと合成Gitで検証する。"""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from contextlib import nullcontext
from uuid import uuid4
from app import models
from app.provisioning_jobs import process_one,QUEUED,UNKNOWN
from app.workspace_provisioner import WorkspaceProvisioner,ProvisioningPolicy
from app.submission_provider import ProvisionerTimeout
from app.task_review import TaskReviewError
from test_auto_workspace_provisioning import AutoWorkspaceProvisioningTests as Fixture


class DurableJobsTests(unittest.TestCase):
    setUpClass=Fixture.__dict__['setUpClass']
    tearDownClass=Fixture.__dict__['tearDownClass']
    tearDown=Fixture.tearDown
    headers=staticmethod(Fixture.headers)
    decode_token=staticmethod(Fixture.decode_token)
    register=Fixture.register
    capture=Fixture.capture
    start=Fixture.start
    request=Fixture.request
    prepared=Fixture.prepared
    preview=Fixture.preview
    open_session=Fixture.open_session
    _fixture_setup=Fixture.setUp
    def setUp(self):
        self._fixture_setup();self.provisioner.asynchronous=True
    def admit(self):
        r=self.request('POST','/environment',{'request_id':str(uuid4())})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['provisioning_state'],'PROVISIONING')
        basis=self.db.get(models.WorkBasis,r.json()['basis_id'])
        return self.db.get(models.WorkWorkspaceProvisioning,basis.workspace_id)

    def test_explicit_unknown_recovery_requires_original_request_and_execution_lock(self):
        from app.provisioning_jobs import AuthorizationDenied, execution_lock
        from app.provisioner_rpc import ProvisionedRuntime
        from unittest.mock import Mock
        row = self.admit()
        row.failure_code = UNKNOWN
        self.db.commit()
        op = self.db.query(models.WorkEnvironmentOperation).filter_by(result_basis_id=row.basis_id).one()
        target = (row.workspace_id, op.request_id)
        runtime = ProvisionedRuntime('ws://editor:8080', '/run/collector/test.sock', 'editor')
        self.driver.recover = Mock()
        self.driver.lookup = Mock(return_value=runtime)
        with self.assertRaises(AuthorizationDenied):
            process_one(self.provisioner, self.db, recovery=(row.workspace_id, str(uuid4())))
        with execution_lock(self.db):
            self.assertFalse(process_one(self.provisioner, self.db, recovery=target))
        self.driver.recover.assert_not_called()
        self.driver.recover.side_effect = RuntimeError('gateway activation unconfirmed')
        self.assertFalse(process_one(self.provisioner, self.db, recovery=target))
        self.db.refresh(row)
        self.assertEqual(row.failure_code, UNKNOWN)
        self.driver.lookup.assert_not_called()
        self.driver.recover.side_effect = None
        self.assertTrue(process_one(self.provisioner, self.db, recovery=target))
        self.assertFalse(process_one(self.provisioner, self.db, recovery=target))
        self.driver.lookup.assert_called_once()
        self.db.refresh(row)
        self.assertEqual(row.state, 'READY')
        self.assertEqual(self.driver.provisioned, [])

    def test_admission_is_durable_and_does_not_call_driver(self):
        row=self.admit();self.assertEqual(row.failure_code,QUEUED)
        self.assertEqual(self.driver.provisioned,[])
        self.assertTrue(process_one(self.provisioner,self.db))
        self.db.expire_all();self.assertEqual(self.db.get(type(row),row.workspace_id).state,'READY')
        self.assertEqual(len(self.driver.provisioned),1)

    def prepare_personal(self):
        from app.editor_password_store import configure
        for table in (models.EditorPasswordAccount, models.EditorPasswordSlot):
            table.__table__.create(self.db.connection(), checkfirst=True)
        configure(self.db,self.member.id,'fixture long passphrase',0,'initialize',b'K'*32)
        self.db.commit()
        self.driver.supports_personal_password=lambda spec: True

    def test_personal_signed_lookup_binding_required_to_mark_applied(self):
        from app.editor_password_store import application_state
        self.prepare_personal()
        receipt = {}
        original = self.driver.provision
        def provision(spec):
            self.assertTrue(spec.credential.phc.startswith('$argon2id$'))
            self.assertNotIn(spec.credential.phc,repr(spec))
            result=original(spec)
            receipt[spec.credential.request_id]=result
            return result
        def lookup(spec):
            self.assertIsNone(spec.credential.phc)
            return receipt[spec.credential.request_id]
        self.driver.provision=provision
        self.driver.lookup=lookup
        with patch.dict('os.environ',{'EDITOR_PASSWORD_KEY_FILE':'fixture'}), patch(
                'app.editor_password_store.load_key',return_value=b'K'*32):
            row=self.admit()
            self.assertEqual(row.failure_code,'PROVISIONING_PASSWORD_QUEUED')
            self.assertTrue(process_one(self.provisioner,self.db))
            self.assertEqual(application_state(self.db,self.member.id,row.workspace_id,row.source_generation),'applied')

    def test_key_loss_after_admission_does_not_dispatch_legacy_provision(self):
        self.prepare_personal()
        with patch.dict('os.environ',{'EDITOR_PASSWORD_KEY_FILE':'fixture'}):
            row=self.admit()
        with patch.dict('os.environ',{'EDITOR_PASSWORD_KEY_FILE':''}):
            self.assertFalse(process_one(self.provisioner,self.db))
        self.db.refresh(row)
        self.assertEqual(row.failure_code,'EDITOR_PASSWORD_UNAVAILABLE')
        self.assertEqual(self.driver.provisioned,[])

    def test_legacy_runtime_cannot_consume_pool_or_reserve_capacity(self):
        self.prepare_personal()
        self.driver.supports_personal_password=lambda spec:False
        with patch.dict('os.environ',{'EDITOR_PASSWORD_KEY_FILE':'fixture'}):
            r=self.request('POST','/environment',{'request_id':str(uuid4())})
        self.assertEqual(r.json()['provisioning_reason'],'EDITOR_PASSWORD_ROUTE_UNVERIFIED')
        self.assertEqual(self.db.query(models.WorkWorkspaceProvisioning).count(),0)
        self.assertEqual(self.db.query(models.EditorPasswordSlot).filter_by(state='ASSIGNED').count(),0)

    def test_personal_reply_loss_reconciles_same_slot_without_resending_hash(self):
        import os
        from app.editor_password_store import configure
        key = os.urandom(32)
        configure(self.db, self.member.id, 'synthetic editor password', 0, 'initialize', key)
        self.db.commit()
        self.driver.supports_personal_password = lambda _: True
        receipt = []
        provision = self.driver.provision
        def lose_reply(spec):
            self.assertTrue(spec.credential.phc.startswith('$argon2id$'))
            receipt.append(provision(spec))
            raise ProvisionerTimeout('Synthetic reply loss')
        def lookup(spec):
            self.assertIsNone(spec.credential.phc)
            self.assertEqual(spec.credential.version, 1)
            return receipt[0]
        self.driver.provision = lose_reply
        self.driver.lookup = lookup
        with patch.dict(os.environ, {'EDITOR_PASSWORD_KEY_FILE': '/fixture/key'}), \
                patch('app.editor_password_store.load_key', return_value=key):
            row = self.admit()
            self.assertFalse(process_one(self.provisioner, self.db))
            self.db.refresh(row)
            self.assertEqual(row.failure_code, UNKNOWN)
            self.assertTrue(process_one(self.provisioner, self.db))
            self.db.refresh(row)
            self.assertEqual(row.state, 'READY')
        self.assertEqual(len(receipt), 1)
        slot = self.db.query(models.EditorPasswordSlot).filter_by(workspace_id=row.workspace_id).one()
        self.assertEqual(slot.state, 'APPLIED')

    def test_runner_checks_shared_authorization_before_and_after_rpc(self):
        # 実際の認可関数をwrapするだけで、本人・担当・対象の検査を迂回しない。
        from app.submissions import lock_target_readonly
        self.admit()
        with patch('app.provisioning_jobs.lock_target_readonly', wraps=lock_target_readonly) as checked:
            self.assertTrue(process_one(self.provisioner, self.db))
        self.assertEqual(checked.call_count, 2)
        self.assertEqual(len(self.driver.provisioned), 1)

    def test_basis_revoked_while_waiting_for_target_lock_is_not_dispatched(self):
        from app.submissions import lock_target_readonly
        row = self.admit()
        basis_id = row.basis_id
        def invalidate_after_lock(*args):
            target = lock_target_readonly(*args)
            self.db.get(models.WorkBasis, basis_id).state = 'REVOKED'
            self.db.flush()
            return target
        with patch('app.provisioning_jobs.lock_target_readonly', side_effect=invalidate_after_lock):
            self.assertFalse(process_one(self.provisioner, self.db))
        self.assertEqual(self.driver.provisioned, [])

    def test_get_status_does_not_execute_or_recover(self):
        row=self.admit();before=row.updated_at
        for _ in range(2):
            response=self.request('GET','/environment')
            self.assertEqual(response.status_code,200)
        self.assertEqual(self.driver.provisioned,[]);self.assertEqual(row.updated_at,before)

    def test_restart_preserves_queue(self):
        row=self.admit()
        restarted=WorkspaceProvisioner(self.driver,asynchronous=True)
        restarted.reconcile_on_startup(self.db)
        self.assertEqual(row.state,'PROVISIONING');self.assertEqual(row.failure_code,QUEUED)
        self.assertTrue(process_one(restarted,self.db));self.assertEqual(len(self.driver.provisioned),1)

    def test_lost_runtime_reply_uses_lookup_without_second_provision(self):
        row=self.admit();original=self.driver.provision;receipt=[]
        def lost(spec):
            receipt.append(original(spec));raise ProvisionerTimeout('Synthetic reply loss')
        self.driver.provision=lost
        self.assertFalse(process_one(self.provisioner,self.db))
        self.db.refresh(row);self.assertEqual(row.failure_code,UNKNOWN)
        self.driver.lookup=lambda spec:receipt[0]
        self.assertTrue(process_one(self.provisioner,self.db))
        self.db.refresh(row);self.assertEqual(row.state,'READY');self.assertEqual(len(self.driver.provisioned),1)

    def test_unknown_without_evidence_never_reexecutes(self):
        row=self.admit();calls=[]
        def fail(spec):calls.append(spec);raise ProvisionerTimeout('Synthetic unknown')
        self.driver.provision=fail
        for _ in range(3):self.assertFalse(process_one(self.provisioner,self.db))
        self.db.refresh(row);self.assertEqual(row.state,'PROVISIONING');self.assertEqual(row.failure_code,UNKNOWN)
        self.assertEqual(len(calls),1)

    def test_revoked_basis_is_not_executed(self):
        row=self.admit();self.task.assignee_id=self.owner.id;self.db.commit()
        self.assertFalse(process_one(self.provisioner,self.db))
        self.db.refresh(row);self.assertEqual(row.state,'FAILED');self.assertEqual(self.driver.provisioned,[])

    def test_queued_requests_reserve_capacity(self):
        self.admit();self.provisioner.policy=ProvisioningPolicy(max_per_member=1,max_total=2)
        with self.assertRaises(TaskReviewError):self.provisioner._check_capacity(self.db,self.member.id)

    def test_ready_commit_reply_loss_does_not_downgrade(self):
        row=self.admit();original=self.db.commit;raised=[]
        def commit():
            original()
            current=self.db.get(type(row),row.workspace_id,populate_existing=True)
            if current.state=='READY' and not raised:
                raised.append(True);raise RuntimeError('Synthetic committed reply loss')
        with patch.object(self.db,'commit',side_effect=commit):process_one(self.provisioner,self.db)
        self.db.refresh(row);self.assertEqual(row.state,'READY');self.assertEqual(len(self.driver.provisioned),1)

    def test_temporary_authorization_storage_failure_keeps_queue(self):
        row=self.admit()
        with patch('app.provisioning_jobs._authorized',side_effect=RuntimeError('Synthetic storage outage')):
            with self.assertRaises(RuntimeError):process_one(self.provisioner,self.db)
        self.db.rollback();self.db.refresh(row)
        self.assertEqual(row.failure_code,QUEUED);self.assertEqual(self.driver.provisioned,[])

    def test_revocation_during_runtime_operation_does_not_publish_ready(self):
        row=self.admit();original=self.driver.provision
        def revoke(spec):
            receipt=original(spec);self.task.assignee_id=self.owner.id;self.db.commit();return receipt
        self.driver.provision=revoke
        self.assertFalse(process_one(self.provisioner,self.db))
        self.db.refresh(row);self.assertEqual(row.state,'PROVISIONING');self.assertEqual(row.failure_code,UNKNOWN)
        self.assertEqual(self.synced_batches,[])

    def test_second_runner_does_not_repeat_completed_job(self):
        self.admit();self.assertTrue(process_one(self.provisioner,self.db))
        other=WorkspaceProvisioner(self.driver,asynchronous=True)
        self.assertFalse(process_one(other,self.db));self.assertEqual(len(self.driver.provisioned),1)

    def test_unknown_is_publicly_distinct_from_failed(self):
        row=self.admit();row.failure_code=UNKNOWN;self.db.commit()
        basis=self.db.get(models.WorkBasis,row.basis_id)
        status=self.provisioner.status_for_basis(self.db,basis,gateway_enabled=True)
        self.assertEqual(status['provisioning_state'],'PROVISIONING')
        self.assertEqual(status['provisioning_reason'],UNKNOWN);self.assertFalse(status['auto_connect_ready'])

    def test_crash_after_claim_never_restarts_docker_without_evidence(self):
        from app.provisioning_jobs import IN_FLIGHT
        row=self.admit();row.failure_code=IN_FLIGHT;self.db.commit()
        restarted=WorkspaceProvisioner(self.driver,asynchronous=True)
        restarted.reconcile_on_startup(self.db)
        self.assertFalse(process_one(restarted,self.db))
        self.db.refresh(row);self.assertEqual(row.failure_code,UNKNOWN)
        self.assertEqual(self.driver.provisioned,[])

    def test_claim_commit_response_loss_never_dispatches_again(self):
        from app.provisioning_jobs import IN_FLIGHT
        row=self.admit();original=self.db.commit;lost=[]
        def commit():
            original()
            current=self.db.get(type(row),row.workspace_id,populate_existing=True)
            if current.failure_code==IN_FLIGHT and not lost:
                lost.append(True);raise RuntimeError('Synthetic claim reply loss')
        with patch.object(self.db,'commit',side_effect=commit):
            with self.assertRaises(RuntimeError):process_one(self.provisioner,self.db)
        self.db.rollback();self.db.refresh(row);self.assertEqual(row.failure_code,IN_FLIGHT)
        self.assertFalse(process_one(self.provisioner,self.db))
        self.assertEqual(self.driver.provisioned,[])

    def test_stopped_runner_does_not_claim_queue(self):
        row=self.admit()
        self.assertFalse(process_one(self.provisioner,self.db,stop_requested=lambda:True))
        self.db.refresh(row);self.assertEqual(row.failure_code,QUEUED)
        self.assertEqual(self.driver.provisioned,[])


class AdvisoryLockContractTests(unittest.TestCase):
    """接続破棄の契約試験。実PostgreSQLのロック成立・解放の実証とは区別する。"""
    def connection(self,fail_commit=None,fail_execute=False):
        class Connection:
            invalidated=False
            commits=0
            def execute(inner,*args,**kwargs):
                if fail_execute:raise RuntimeError('Synthetic request loss')
                return SimpleNamespace(scalar=lambda:True)
            def commit(inner):
                inner.commits+=1
                if inner.commits==fail_commit:raise RuntimeError('Synthetic commit reply loss')
            def invalidate(inner):inner.invalidated=True
        conn=Connection()
        engine=SimpleNamespace(dialect=SimpleNamespace(name='postgresql'),connect=lambda:nullcontext(conn))
        return conn,SimpleNamespace(get_bind=lambda:engine)

    def test_acquire_commit_reply_loss_discards_session_lock_connection(self):
        from app.provisioning_jobs import execution_lock
        conn,db=self.connection(fail_commit=1)
        with self.assertRaises(RuntimeError):
            with execution_lock(db):self.fail('Unconfirmed lock must not execute work')
        self.assertTrue(conn.invalidated)

    def test_uncertain_acquisition_discards_connection(self):
        from app.provisioning_jobs import execution_lock
        conn,db=self.connection(fail_execute=True)
        with self.assertRaises(RuntimeError):
            with execution_lock(db):self.fail('Unknown lock must not execute work')
        self.assertTrue(conn.invalidated)

    def test_unlock_commit_reply_loss_discards_connection(self):
        from app.provisioning_jobs import execution_lock
        conn,db=self.connection(fail_commit=2)
        with self.assertRaises(RuntimeError):
            with execution_lock(db) as acquired:self.assertTrue(acquired)
        self.assertTrue(conn.invalidated)

# fixtureのTestCaseを別名で再収集し、既存試験を重複実行することは避ける。
del Fixture
if __name__=='__main__':unittest.main()
