import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy.orm import Session

from app import models
from app.saved_work_handoff import prepare_handoff
from app.submission_provider import ProviderUnavailable
from app.task_review import TaskReviewError
from app.work_environment import SnapshotEditingSessions, WorkEnvironment
from app.workspace_provisioner import WorkspaceProvisioner, ProvisioningPolicy
import test_editor_availability as fixtures


class HandoffPostgresTests(unittest.TestCase):
    setUp = fixtures.PostgresReservationTests.setUp

    def test_failed_update_preserves_processing(self):
        self._exercise(fail_update=True)

    def test_lost_response_after_initialization(self):
        self._exercise(fail_update=False, lost_reply=True)

    def test_competing_handoffs_and_unknown(self):
        self._exercise(fail_update=False)

    def _exercise(self, *, fail_update, lost_reply=False):
        from app.team_cleanup import CleanupPending, _inventory
        initial_inventory = _inventory(self.db, 1)
        # 実DBの受付と容量判定を検証。外部のGit、保存読取り、初期化応答を模擬する。
        old_id = self.args.basis
        sid = SnapshotEditingSessions(self.db).open(self.member, self.db.get(models.WorkBasis, old_id))['session_id']
        self.db.commit()
        git = Mock()
        git.main_commit.return_value = 'a' * 40
        source = SimpleNamespace(id=str(uuid4()), commit_id='b' * 40)
        history = SimpleNamespace(operation_id=str(uuid4()), main_after='a' * 40)
        adapter = Mock()
        adapter.saved_snapshot.return_value = {'index.html': ('100644', b'local')}
        adapter.initialize_handoff.side_effect = ConnectionError('synthetic')
        request_id = str(uuid4())
        def call(req=None, token=None, maximum=2):
            with Session(self.engine) as db:
                service = Mock(db=db, workspaces=adapter)
                service.session_factory.return_value = nullcontext(git)
                def basis(g, actor, previous):
                    from app.submissions import lock_target
                    return db.get(models.WorkBasis, old_id), lock_target(db, actor, 1, 1, 1)
                service._basis.side_effect = basis
                policy = ProvisioningPolicy(max_per_member=2, max_total=2, max_retained=maximum)
                runtime = WorkEnvironment(service, SnapshotEditingSessions(db),
                                          provisioner=WorkspaceProvisioner(Mock(), policy=policy))
                return prepare_handoff(runtime, db.get(models.User, 2), 1, 1, 1, old_id, sid, req, token)

        with patch('app.saved_work_handoff._integrated', return_value=(source, history, history.main_after)), \
             patch('app.task_review.checked_files', return_value={}):
            token = call()['handoff_digest']
            with self.assertRaisesRegex(TaskReviewError, 'RETAINED_CAPACITY'):
                call(request_id, token, 1)
            adapter.initialize_handoff.assert_not_called()
            saved = adapter.saved_snapshot.return_value
            adapter.saved_snapshot.side_effect = [saved, saved, {}]
            if fail_update:
                from sqlalchemy import event
                def reject_update(conn, cursor, statement, parameters, context, executemany):
                    if statement.startswith('UPDATE work_environment_operations'):
                        raise RuntimeError('synthetic update failure')
                event.listen(self.engine, 'before_cursor_execute', reject_update)
                try:
                    with self.assertRaises(ProviderUnavailable):
                        call(request_id, token)
                finally:
                    event.remove(self.engine, 'before_cursor_execute', reject_update)
                adapter.initialize_handoff.assert_not_called()
                self.assertEqual(call(request_id, token)['state'], 'PROCESSING')
                with self.assertRaisesRegex(TaskReviewError, 'RETAINED_CAPACITY'):
                    WorkspaceProvisioner(Mock(), policy=ProvisioningPolicy(
                        max_total=2, max_per_member=2, max_retained=2)).check_retained_capacity(self.db)
                return
            failed = call(request_id, token)
            self.assertEqual(failed['state'], 'FAILED')
            self.assertIsNone(failed['basis_id'])
            self.assertEqual(call(request_id, token), failed)
            adapter.initialize_handoff.assert_not_called()
            self.assertTrue(self.db.query(models.WorkWorkspaceProvisioning).one().reservation_held)
            self.assertEqual(_inventory(self.db, 1), initial_inventory)
            adapter.saved_snapshot.side_effect = None
            request_id = str(uuid4())
            if lost_reply:
                completed = []
                def lose_reply(target, head, basis, files, request, baseline):
                    completed.append(request)
                    raise TimeoutError('synthetic response loss')
                adapter.initialize_handoff.side_effect = lose_reply
                with self.assertRaises(ProviderUnavailable):
                    call(request_id, token)
                self.assertEqual(call(request_id, token)['state'], 'PROCESSING')
                self.assertEqual(completed, [request_id])
                with self.assertRaises(CleanupPending):
                    _inventory(self.db, 1)
                return
            gate = Barrier(2, timeout=10)
            def compete(_):
                gate.wait()
                try:
                    return call(request_id, token)['state']
                except ProviderUnavailable:
                    return 'UNKNOWN'
            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(pool.map(compete, range(2)), ['UNKNOWN', 'PROCESSING'])
            self.assertEqual(call(request_id, token)['state'], 'PROCESSING')
            with self.assertRaisesRegex(TaskReviewError, 'ENVIRONMENT_OUTCOME_UNKNOWN'):
                call(str(uuid4()), token)
            adapter.initialize_handoff.assert_called_once()
            self.assertEqual(self.db.query(models.WorkEnvironmentOperation).filter_by(request_id=request_id).count(), 1)
            self.assertEqual(self.db.query(models.WorkBasis).count(), 1)
            policy = ProvisioningPolicy(max_total=2, max_per_member=2, max_retained=2)
            with self.assertRaisesRegex(TaskReviewError, 'RETAINED_CAPACITY'):
                WorkspaceProvisioner(Mock(), policy=policy).check_retained_capacity(self.db)
