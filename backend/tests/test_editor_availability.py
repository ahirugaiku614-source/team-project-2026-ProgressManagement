from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app import models
from app.editor_availability import AvailabilityBlocked, closed_editor_state, run
from app.submission_provider import ProviderUnavailable
from app.workspace_provisioner import ProvisioningPolicy, WorkspaceProvisioner
from app.task_review import TaskReviewError
import test_auto_workspace_provisioning as fixtures


class EditorAvailabilityTests(unittest.TestCase):
    setUpClass = fixtures.AutoWorkspaceProvisioningTests.__dict__['setUpClass']
    tearDownClass = fixtures.AutoWorkspaceProvisioningTests.__dict__['tearDownClass']
    tearDown = fixtures.AutoWorkspaceProvisioningTests.tearDown
    setUp = fixtures.AutoWorkspaceProvisioningTests.setUp
    headers = staticmethod(fixtures.AutoWorkspaceProvisioningTests.headers)
    decode_token = staticmethod(fixtures.AutoWorkspaceProvisioningTests.decode_token)
    register = fixtures.AutoWorkspaceProvisioningTests.register
    capture = fixtures.AutoWorkspaceProvisioningTests.capture
    start = fixtures.AutoWorkspaceProvisioningTests.start
    prepared = fixtures.AutoWorkspaceProvisioningTests.prepared
    preview = fixtures.AutoWorkspaceProvisioningTests.preview
    request = fixtures.AutoWorkspaceProvisioningTests.request
    open_session = fixtures.AutoWorkspaceProvisioningTests.open_session

    def create_ready_editor(self):
        request_id = str(uuid4())
        response = self.request('POST', '/environment', {'request_id': request_id})
        self.assertEqual(response.status_code, 200)
        basis = self.db.get(models.WorkBasis, response.json()['basis_id'])
        return SimpleNamespace(
            workspace=basis.workspace_id, basis=basis.id, generation=basis.source_generation,
            request=request_id, operation_id=str(uuid4()), container_id='a'*64, files='b'*64,
            quiescent=True,
        )

    def test_closed_gate_is_durable_before_rpc_and_old_session_stays_revoked(self):
        args = self.create_ready_editor()
        sid = self.open_session(self.db.get(models.WorkBasis, args.basis))
        driver = Mock()

        def reply(spec, request, operation, action, **pins):
            self.assertEqual(spec.workspace_id, args.workspace)
            self.assertEqual((request, operation), (args.request, args.operation_id))
            self.assertEqual(pins, {'container_id': args.container_id, 'files': args.files})
            self.assertEqual(closed_editor_state(self.db, args.workspace),
                             'SUSPENDING' if action == 'suspend' else 'RESUMING')
            return 'SUSPENDED' if action == 'suspend' else 'RESUMED'

        driver.editor_availability.side_effect = reply
        self.assertEqual(run(self.db, driver, 'suspend', args)['state'], 'SUSPENDED')
        self.assertIsNotNone(self.db.get(models.WorkEditingSession, sid).revoked_at)
        status = self.request('GET', '/environment').json()
        self.assertEqual(status['editor_availability'], 'SUSPENDED')
        self.assertTrue(status['resume_capacity'])
        self.assertFalse(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        self.assertEqual(status['provisioning_state'], 'READY')
        self.assertFalse(status['auto_connect_ready'])
        path = '/' + args.basis + '/editing-sessions'
        self.assertEqual(self.request('POST', path, {}).status_code, 403)
        self.assertEqual(run(self.db, driver, 'resume', args, policy=self.provisioner.policy)['state'], 'RESUMED')
        self.assertTrue(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        self.assertEqual(self.request('POST', path, {}).status_code, 201)
        self.assertIsNotNone(self.db.get(models.WorkEditingSession, sid).revoked_at)
        self.assertEqual(len(self.driver.provisioned), 1)

    def test_unknown_response_reconciles_only_by_signed_status(self):
        args = self.create_ready_editor()
        driver = Mock()
        driver.editor_availability.side_effect = (
            ProviderUnavailable('test response loss'), 'SUSPENDED',
            ProviderUnavailable('test response loss'), 'RESUMED',
        )
        with self.assertRaises(ProviderUnavailable):
            run(self.db, driver, 'suspend', args)
        self.db.rollback()
        self.assertEqual(closed_editor_state(self.db, args.workspace), 'SUSPENDING')
        self.assertTrue(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        self.assertEqual(run(self.db, driver, 'suspend', args)['state'], 'SUSPENDED')
        self.assertFalse(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        with self.assertRaises(ProviderUnavailable):
            run(self.db, driver, 'resume', args, policy=self.provisioner.policy)
        self.db.rollback()
        self.assertEqual(closed_editor_state(self.db, args.workspace), 'RESUMING')
        self.assertTrue(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        self.assertEqual(run(self.db, driver, 'status', args)['state'], 'RESUMED')
        self.assertEqual([call.args[3] for call in driver.editor_availability.call_args_list],
                         ['suspend', 'status', 'resume', 'status'])

    def second_basis(self):
        original = self.db.query(models.WorkBasis).one()
        basis = models.WorkBasis(**{k: getattr(original, k) for k in (
            'team_id', 'project_id', 'member_id', 'source_generation', 'binding_version',
            'base_commit', 'policy_version', 'state', 'created_at')},
            id=str(uuid4()), workspace_id=str(uuid4()), task_id=999, folder_path='assignments/task-999')
        self.db.add(basis)
        self.db.commit()
        return basis

    def test_released_slot_reused_and_retained_limit_still_enforced(self):
        args = self.create_ready_editor()
        driver = Mock()
        driver.editor_availability.return_value = 'SUSPENDED'
        run(self.db, driver, 'suspend', args)
        self.provisioner.reconcile_on_startup(self.db)
        self.assertEqual(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).state, 'READY')
        policy = ProvisioningPolicy(max_total=1, max_per_member=1, max_retained=2)
        prov = WorkspaceProvisioner(driver, policy=policy, asynchronous=True)
        other = self.second_basis()
        prov.provision(self.db, self.member, other)
        self.assertFalse(prov.has_editor_capacity(self.db, self.owner.id))
        blocked = run(self.db, driver, 'resume', args, policy=policy)
        self.assertEqual(blocked['reason'], 'PROVISIONING_CAPACITY_EXCEEDED')
        self.assertFalse(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        self.assertEqual(driver.editor_availability.call_count, 1)
        per_member = WorkspaceProvisioner(driver, policy=ProvisioningPolicy(max_total=2, max_per_member=1))
        self.assertTrue(per_member.has_editor_capacity(self.db, self.owner.id))
        self.assertFalse(per_member.has_editor_capacity(self.db, self.member.id))
        with self.assertRaisesRegex(TaskReviewError, 'RETAINED_CAPACITY'):
            per_member._check_capacity(self.db, self.owner.id)

    def test_processing_after_basis_commit_counts_the_same_workspace_once(self):
        args = self.create_ready_editor()
        op = self.db.query(models.WorkEnvironmentOperation).one()
        op.state = 'PROCESSING'
        self.db.commit()
        with patch.dict('os.environ', EDITOR_MAX_RETAINED='2'):
            self.provisioner.policy = ProvisioningPolicy(max_total=1, max_per_member=1)
        check = self.provisioner.check_retained_capacity
        check(self.db)
        self.second_basis()
        with self.assertRaisesRegex(TaskReviewError, 'RETAINED_CAPACITY'):
            check(self.db)
        check(self.db, excluding_workspace=args.workspace)

    def test_unresolved_preparation_and_unknown_deployment_keep_distinct_slots(self):
        args = self.create_ready_editor()
        row = self.db.get(models.WorkWorkspaceProvisioning, args.workspace)
        row.state, row.failure_code = 'PROVISIONING', 'PROVISIONING_RESULT_UNKNOWN'
        op = self.db.query(models.WorkEnvironmentOperation).one()
        self.provisioner.policy = ProvisioningPolicy(max_total=1, max_per_member=1, max_retained=2)
        for state, result in [('PRE_RPC', None), ('PROCESSING', None), ('PROCESSING', str(uuid4()))]:
            op.state, op.result_basis_id, op.base_commit = state, result, None
            self.db.commit()
            with self.assertRaisesRegex(TaskReviewError, 'RETAINED_CAPACITY'):
                self.provisioner.check_retained_capacity(self.db)
            self.assertFalse(self.provisioner.has_editor_capacity(self.db, row.member_id))

    def test_retained_limit_blocks_preparation_before_workspace_creation(self):
        args = self.create_ready_editor()
        self.provisioner.policy = ProvisioningPolicy(max_total=1, max_per_member=1)
        sid = self.open_session(self.db.get(models.WorkBasis, args.basis))
        response = self.request('POST', '/environment', {
            'request_id': str(uuid4()), 'previous_basis_id': args.basis, 'session_id': sid})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail']['code'], 'PROVISIONING_RETAINED_CAPACITY_EXCEEDED')
        self.assertEqual(self.db.query(models.WorkBasis).count(), 1)
        self.assertEqual(self.db.query(models.WorkEnvironmentOperation).count(), 1)

    def test_startup_keeps_unknown_and_missing_capacity_policy_cannot_start(self):
        args = self.create_ready_editor()
        driver = Mock()
        driver.editor_availability.return_value = 'SUSPENDED'
        run(self.db, driver, 'suspend', args)
        with self.assertRaises(AvailabilityBlocked):
            run(self.db, driver, 'resume', args)
        self.db.rollback()
        driver.editor_availability.assert_called_once()
        self.assertFalse(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        policy = ProvisioningPolicy(max_total=1, max_per_member=1, max_retained=2)
        prov = WorkspaceProvisioner(driver, policy=policy, asynchronous=True)
        other = self.second_basis()
        prov.provision(self.db, self.member, other)
        row = self.db.get(models.WorkWorkspaceProvisioning, other.workspace_id)
        row.failure_code = 'PROVISIONING_RESULT_UNKNOWN'
        self.db.commit()
        for current in (prov, self.provisioner):
            current.reconcile_on_startup(self.db)
            self.assertEqual(row.failure_code, 'PROVISIONING_RESULT_UNKNOWN')
            self.assertFalse(prov.has_editor_capacity(self.db, self.owner.id))
            self.assertEqual(closed_editor_state(self.db, args.workspace), 'SUSPENDED')

    def test_legacy_operation_never_releases_its_reservation(self):
        args = self.create_ready_editor()
        self.db.add(models.WorkEditorAvailability(operation_id=args.operation_id,
            workspace_id=args.workspace, basis_id=args.basis, generation=1, request_id=args.request,
            container_id=args.container_id, files=args.files, state='SUSPENDING'))
        self.db.commit()
        driver = Mock()
        driver.editor_availability.side_effect = ['MISSING', 'SUSPENDED', 'RESUMED']
        self.assertEqual(run(self.db, driver, 'status', args)['state'], 'SUSPENDING')
        self.assertEqual(run(self.db, driver, 'status', args)['state'], 'SUSPENDED')
        self.assertTrue(self.db.get(models.WorkWorkspaceProvisioning, args.workspace).reservation_held)
        policy = ProvisioningPolicy(max_total=1, max_per_member=1)
        self.assertEqual(run(self.db, driver, 'resume', args, policy=policy)['state'], 'RESUMED')
        self.assertEqual([c.args[3] for c in driver.editor_availability.call_args_list], ['status','status','resume'])

    def test_requires_operator_confirmation_and_rejects_changed_pins(self):
        args = self.create_ready_editor()
        driver = Mock()
        args.quiescent = False
        with self.assertRaises(AvailabilityBlocked):
            run(self.db, driver, 'suspend', args)
        self.db.rollback()
        driver.editor_availability.return_value = 'SUSPENDED'
        args.quiescent = True
        self.assertEqual(run(self.db, driver, 'suspend', args)['state'], 'SUSPENDED')
        args.files = 'c'*64
        with self.assertRaises(AvailabilityBlocked):
            run(self.db, driver, 'resume', args)
        self.assertEqual(driver.editor_availability.call_count, 1)

    def test_only_confirmed_drain_allows_same_operation_to_resume_suspending(self):
        args = self.create_ready_editor()
        driver = Mock()
        driver.editor_availability.side_effect = ['DRAINING', 'MISSING', 'DRAINING', 'DRAINING', 'SUSPENDED']
        first = run(self.db, driver, 'suspend', args)
        self.assertEqual(first, {'operation_id': args.operation_id, 'state': 'SUSPENDING', 'runtime_state': 'DRAINING'})
        self.assertEqual(run(self.db, driver, 'suspend', args)['runtime_state'], 'MISSING')
        self.assertEqual(run(self.db, driver, 'status', args), first)
        self.assertEqual(run(self.db, driver, 'suspend', args)['state'], 'SUSPENDED')
        calls = driver.editor_availability.call_args_list
        self.assertEqual([call.args[3] for call in calls], ['suspend', 'status', 'status', 'status', 'suspend'])
        self.assertTrue(all(call.args[2] == args.operation_id for call in calls))

    def test_drain_retry_still_requires_confirmation_and_an_applied_password(self):
        args = self.create_ready_editor()
        basis = self.db.get(models.WorkBasis, args.basis)
        account = models.EditorPasswordAccount(user_id=basis.member_id, version=2, verifier=b'test')
        slot = models.EditorPasswordSlot(
            id=str(uuid4()), user_id=basis.member_id, version=2, state='APPLIED',
            workspace_id=args.workspace, generation=args.generation, request_id=args.request, ciphertext=b'test',
        )
        self.db.add_all([account, slot])
        self.db.commit()
        driver = Mock()
        driver.editor_availability.return_value = 'DRAINING'
        run(self.db, driver, 'suspend', args)
        args.quiescent = False
        with self.assertRaises(AvailabilityBlocked):
            run(self.db, driver, 'suspend', args)
        self.db.rollback()
        args.quiescent = True
        slot.state = 'PENDING_RESET'
        slot.ciphertext = None
        self.db.commit()
        with self.assertRaises(AvailabilityBlocked):
            run(self.db, driver, 'suspend', args)
        self.assertEqual([call.args[3] for call in driver.editor_availability.call_args_list],
                         ['suspend', 'status', 'status'])

    def test_pending_password_reset_does_not_close_gate_or_revoke_session(self):
        args = self.create_ready_editor()
        basis = self.db.get(models.WorkBasis, args.basis)
        sid = self.open_session(basis)
        self.db.add(models.EditorPasswordAccount(user_id=basis.member_id, version=2, verifier=b'test'))
        self.db.add(models.EditorPasswordSlot(
            id=str(uuid4()), user_id=basis.member_id, version=1, state='PENDING_RESET',
            workspace_id=args.workspace, generation=args.generation, request_id=args.request,
        ))
        self.db.commit()
        driver = Mock()
        with self.assertRaises(AvailabilityBlocked):
            run(self.db, driver, 'suspend', args)
        self.db.rollback()
        self.assertIsNone(closed_editor_state(self.db, args.workspace))
        self.assertIsNone(self.db.get(models.WorkEditingSession, sid).revoked_at)
        driver.editor_availability.assert_not_called()


class PostgresReservationTests(unittest.TestCase):
    second_basis = EditorAvailabilityTests.second_basis

    def setUp(self):
        from test_team_cleanup import TeamCleanupTests
        TeamCleanupTests.setUp(self)
        if self.engine.dialect.name != 'postgresql':
            self.skipTest('PostgreSQL only')
        TeamCleanupTests.workspace(self, 'READY')
        self.db.get(models.Team, 1).deleting = False
        self.member = models.User(id=2, firebase_uid='trial', email='trial@example.invalid')
        self.db.add(self.member)
        self.db.flush()
        self.db.add(models.TeamMember(team_id=1, user_id=2, role='member'))
        self.db.add(models.Task(id=1, team_id=1, project_id=1, title='test', user_id=1, assignee_id=2))
        self.db.flush()
        basis = self.db.query(models.WorkBasis).one()
        basis.member_id, basis.state = 2, 'ACTIVE'
        self.db.add(models.TaskSubmissionTarget(task_id=1, project_id=1, student_id=2,
                    folder_path=basis.folder_path, registered_by=1))
        self.db.query(models.WorkWorkspaceProvisioning).one().member_id = 2
        op = self.db.query(models.WorkEnvironmentOperation).one()
        op.member_id = 2
        self.args = SimpleNamespace(workspace=basis.workspace_id, basis=basis.id, generation=1,
            request=op.request_id, operation_id=str(uuid4()), container_id='a'*64, files='b'*64, quiescent=True)
        self.db.commit()

    def test_concurrent_resume_starts_only_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from sqlalchemy.orm import Session
        driver = Mock()
        driver.editor_availability.return_value = 'SUSPENDED'
        run(self.db, driver, 'suspend', self.args)
        policy = ProvisioningPolicy(max_total=1, max_per_member=1)
        started, finish = Event(), Event()

        def start(*args, **kwargs):
            started.set()
            self.assertTrue(finish.wait(10))
            return 'RESUMED'

        def resume():
            with Session(self.engine) as db:
                return run(db, driver, 'resume', self.args, policy=policy)

        driver.editor_availability.reset_mock()
        driver.editor_availability.side_effect = start
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(resume)
            try:
                self.assertTrue(started.wait(10))
                self.assertTrue(self.db.get(models.WorkWorkspaceProvisioning, self.args.workspace).reservation_held)
                self.assertEqual(closed_editor_state(self.db, self.args.workspace), 'RESUMING')
                with self.assertRaises(AvailabilityBlocked):
                    resume()
            finally:
                finish.set()
            self.assertEqual(first.result()['state'], 'RESUMED')
        self.assertEqual(resume()['state'], 'RESUMED')
        driver.editor_availability.assert_called_once()

    def test_postgres_resume_and_new_provision_compete_for_one_slot(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from sqlalchemy.orm import Session

        args = self.args
        driver = Mock()
        driver.editor_availability.return_value = 'SUSPENDED'
        run(self.db, driver, 'suspend', args)
        other_id = self.second_basis().id
        actor_id = self.member.id
        self.db.commit()
        policy = ProvisioningPolicy(max_total=1, max_per_member=1, max_retained=2)
        prov = WorkspaceProvisioner(driver, policy=policy, asynchronous=True)
        barrier = Barrier(2, timeout=10)
        driver.editor_availability.reset_mock()
        driver.editor_availability.return_value = 'RESUMED'

        def compete(action):
            with Session(self.engine) as db:
                barrier.wait()
                if action == 'resume':
                    return run(db, driver, action, args, policy=policy)['state'] == 'RESUMED'
                try:
                    status = prov.provision(db, db.get(models.User, actor_id), db.get(models.WorkBasis, other_id))
                    return status['provisioning_state'] == 'PROVISIONING'
                except TaskReviewError as exc:
                    self.assertEqual(exc.code, 'PROVISIONING_CAPACITY_EXCEEDED')
                    return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            resumed, provisioned = pool.map(compete, ['resume', 'provision'])
        self.assertNotEqual(resumed, provisioned)
        self.assertEqual(driver.editor_availability.call_count, int(resumed))
        self.assertEqual(self.db.query(models.WorkWorkspaceProvisioning).filter_by(reservation_held=True).count(), 1)
