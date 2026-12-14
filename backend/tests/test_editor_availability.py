from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4

from app import models
from app.editor_availability import AvailabilityBlocked, closed_editor_state, run
from app.submission_provider import ProviderUnavailable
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
        self.assertEqual(status['provisioning_state'], 'READY')
        self.assertFalse(status['auto_connect_ready'])
        path = '/' + args.basis + '/editing-sessions'
        self.assertEqual(self.request('POST', path, {}).status_code, 403)
        self.assertEqual(run(self.db, driver, 'resume', args)['state'], 'RESUMED')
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
        self.assertEqual(run(self.db, driver, 'suspend', args)['state'], 'SUSPENDED')
        with self.assertRaises(ProviderUnavailable):
            run(self.db, driver, 'resume', args)
        self.db.rollback()
        self.assertEqual(closed_editor_state(self.db, args.workspace), 'RESUMING')
        self.assertEqual(run(self.db, driver, 'status', args)['state'], 'RESUMED')
        self.assertEqual([call.args[3] for call in driver.editor_availability.call_args_list],
                         ['suspend', 'status', 'resume', 'status'])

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
