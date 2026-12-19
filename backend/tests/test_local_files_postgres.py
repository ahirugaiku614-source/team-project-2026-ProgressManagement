"""独立した一時PostgreSQL専用。GitとInitializerの入出力だけを合成する。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
from pathlib import Path
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.orm import Session

from app import models as m
from app.saved_work_handoff import prepare_handoff
from app.submission_provider import ProviderUnavailable
from app.task_review import TaskReviewError, TaskReviewService, binding_version
from app.task_review_api import HandoffPreviewInput, LocalPreviewInput, LocalImportInput
from app.work_environment import SnapshotEditingSessions, WorkEnvironment
from app.workspace_provisioner import ProvisioningPolicy, WorkspaceProvisioner
from app.workspace_scope import WorkspaceInitialization
from test_projects import test_engine, close_test_engine
import test_editor_availability as fixtures


class LocalMigration(unittest.TestCase):
    def test_migration_023_to_024(self):
        engine = test_engine()
        self.addCleanup(close_test_engine, engine)
        if engine.dialect.name != 'postgresql':
            self.skipTest('PostgreSQL only')
        migrations = Path(__file__).parents[1] / 'migrations'
        # 023の適用対象となる既存の2表に、従来の行を用意する。
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE work_bases(id varchar(36) PRIMARY KEY, state text)')
            conn.exec_driver_sql('CREATE TABLE work_environment_operations(id varchar(36) PRIMARY KEY, state text)')
            conn.exec_driver_sql("INSERT INTO work_bases VALUES ('old','ACTIVE')")
            conn.exec_driver_sql("INSERT INTO work_environment_operations VALUES ('pending','PROCESSING')")
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            conn.exec_driver_sql((migrations / '023_saved_work_handoff.sql').read_text(encoding='utf-8'))
            conn.exec_driver_sql("INSERT INTO work_environment_operations VALUES ('prior','CONFIRMED','{}')")
            conn.exec_driver_sql((migrations / '024_local_file_exports.sql').read_text(encoding='utf-8'))
            self.assertEqual(conn.exec_driver_sql('SELECT * FROM work_bases').all(), [('old', 'ACTIVE')])
            self.assertEqual(conn.exec_driver_sql('SELECT * FROM work_environment_operations ORDER BY id').all(),
                             [('pending', 'PROCESSING', None), ('prior', 'CONFIRMED', '{}')])
            conn.exec_driver_sql("INSERT INTO local_file_exports VALUES ('e','old','b','h','{}',CURRENT_TIMESTAMP)")
            self.assertEqual(conn.exec_driver_sql("SELECT basis_id FROM local_file_exports WHERE id='e'").scalar(), 'old')


class LocalPostgres(unittest.TestCase):
    def setUp(self):
        fixtures.PostgresReservationTests.setUp(self)
        old = self.db.get(m.WorkBasis, self.args.basis)
        old.binding_version = binding_version(self.db, 1)
        self.db.commit()
        sid = SnapshotEditingSessions(self.db).open(self.member, old)['session_id']
        self.scope = dict(previous_basis_id=old.id, session_id=sid)
        self.git = Mock()
        self.git.main_commit.return_value = self.git.basis_ref.return_value = old.base_commit
        self.git.run.return_value = old.base_commit.encode()
        self.git.journal_read.return_value = TaskReviewService._basis_record(old)
        self.files = {'a.txt': ('100644', b'original')}
        self.adapter = Mock()
        self.adapter.verify.return_value = True
        self.adapter.saved_snapshot.side_effect = lambda *_: dict(self.files)
        self.adapter.initialize_handoff.side_effect = lambda target, head, bid, *_: WorkspaceInitialization(
            bid, target, head, str(uuid4()), 1)
        git_files = patch('app.task_review.checked_files', return_value={old.folder_path + '/a.txt': self.files['a.txt']})
        git_files.start()
        self.addCleanup(git_files.stop)
        self.db.commit()

    def call(self, payload, *, member=2, retained=2, active=2):
        policy = ProvisioningPolicy(max_total=active, max_per_member=active, max_retained=retained)
        with Session(self.engine) as db:
            service = TaskReviewService(db, workspaces=self.adapter, session_factory=lambda _: nullcontext(self.git))
            prov = WorkspaceProvisioner(Mock(), policy=policy, asynchronous=True)
            runtime = WorkEnvironment(service, SnapshotEditingSessions(db), provisioner=prov)
            return prepare_handoff(runtime, db.get(m.User, member), 1, 1, 1, str(payload.previous_basis_id),
                str(payload.session_id), str(payload.request_id) if hasattr(payload, 'request_id') else None,
                getattr(payload, 'handoff_digest', None), local=payload)

    def prepare(self):
        output = self.call(HandoffPreviewInput(**self.scope))
        record = self.db.get(m.LocalFileExport, output['export_id'])
        self.assertEqual(record.basis_id, self.args.basis)
        self.assertEqual(record.head, 'f' * 40)
        self.assertNotIn('original', record.manifest)
        self.assertEqual(json.loads(record.manifest)['a.txt'][1], output['files'][0]['sha256'])
        self.db.commit()
        selection = dict(**self.scope, export_id=record.id, files=[{'path': 'a.txt', 'content': 'edited'}], deletions=[])
        preview = self.call(LocalPreviewInput(**selection))
        self.db.commit()
        return LocalImportInput(**selection, request_id=uuid4(), handoff_digest=preview['handoff_digest'])

    def check_preserved(self):
        with Session(self.engine) as db:
            self.assertEqual(db.get(m.WorkBasis, self.args.basis).workspace_id, self.args.workspace)
            self.assertTrue(db.get(m.WorkWorkspaceProvisioning, self.args.workspace).reservation_held)
            self.assertEqual(db.query(m.WorkBasis).count(), 1)
            self.assertEqual(db.query(m.ChangeRequest).count(), 0)
            self.assertEqual(db.query(m.TaskSubmission).count(), 0)
        self.assertEqual(self.files['a.txt'][1], b'original')

    def test_duplicate_import_and_capacity(self):
        req = self.prepare()
        for limits in ({'retained': 1}, {'active': 1}):
            with self.assertRaisesRegex(TaskReviewError, 'CAPACITY'):
                self.call(req, **limits)
        self.adapter.initialize_handoff.assert_not_called()
        result = self.call(req)
        self.assertEqual(result['state'], 'CONFIRMED')
        self.assertEqual(self.call(req)['basis_id'], result['basis_id'])
        self.adapter.initialize_handoff.assert_called_once()
        self.assertEqual(self.db.query(m.WorkWorkspaceProvisioning).filter_by(reservation_held=True).count(), 2)
        self.assertEqual(self.db.query(m.WorkEnvironmentOperation).filter_by(request_id=str(req.request_id)).count(), 1)
        self.assertNotEqual(self.db.get(m.WorkBasis, result['basis_id']).workspace_id, self.args.workspace)
        self.assertEqual(self.db.query(m.TaskSubmission).count(), 0)

    def test_pre_rpc_failure_and_ambiguous_record(self):
        req = self.prepare()
        self.adapter.saved_snapshot.side_effect = [self.files, self.files, {}]
        def fail_update(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith('UPDATE work_environment_operations'):
                raise RuntimeError('合成障害')
        event.listen(self.engine, 'before_cursor_execute', fail_update)
        try:
            with self.assertRaises(ProviderUnavailable):
                self.call(req)
        finally:
            event.remove(self.engine, 'before_cursor_execute', fail_update)
        self.assertEqual(self.call(req)['state'], 'PROCESSING')
        self.adapter.initialize_handoff.assert_not_called()
        self.check_preserved()

    def test_concurrent_and_post_rpc_loss(self):
        req = self.prepare()
        self.adapter.initialize_handoff.side_effect = TimeoutError()
        gate = Barrier(2, timeout=15)
        def compete(_):
            gate.wait()
            try:
                return self.call(req)['state']
            except ProviderUnavailable:
                return 'UNKNOWN'
        with ThreadPoolExecutor(2) as workers:
            self.assertCountEqual(workers.map(compete, range(2)), ['UNKNOWN', 'PROCESSING'])
        self.assertEqual(self.call(req)['state'], 'PROCESSING')
        with self.assertRaisesRegex(TaskReviewError, 'ENVIRONMENT_OUTCOME_UNKNOWN'):
            self.call(req.model_copy(update={'request_id': uuid4()}))
        self.adapter.initialize_handoff.assert_called_once()
        self.check_preserved()

    def test_distinct_requests_compete_for_last_slot(self):
        first = self.prepare()
        second = first.model_copy(update={'request_id': uuid4()})
        gate = Barrier(2, timeout=15)
        def compete(req):
            gate.wait()
            try:
                return self.call(req)['state']
            except TaskReviewError as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(compete, (first, second)))
        self.assertEqual(results.count('CONFIRMED'), 1)
        self.assertTrue(set(results) <= {'CONFIRMED', 'WORK_BASIS_INACTIVE', 'ENVIRONMENT_OUTCOME_UNKNOWN',
                                         'PROVISIONING_RETAINED_CAPACITY_EXCEEDED'})
        self.adapter.initialize_handoff.assert_called_once()
        self.assertEqual(self.db.query(m.WorkBasis).count(), 2)
        self.assertEqual(self.db.query(m.WorkWorkspaceProvisioning).filter_by(reservation_held=True).count(), 2)

    def test_pre_rpc_failure_is_recorded_without_new_workspace(self):
        req = self.prepare()
        self.adapter.saved_snapshot.side_effect = [self.files, self.files, {}]
        result = self.call(req)
        self.assertEqual((result['state'], result['basis_id']), ('FAILED', None))
        self.assertEqual(self.call(req), result)
        self.adapter.initialize_handoff.assert_not_called()
        self.check_preserved()

    def test_identity_basis_generation_and_preview(self):
        from app.submission_scope import TargetForbidden, TargetInvalid
        req = self.prepare()
        with self.assertRaises((TargetForbidden, TargetInvalid)):
            self.call(req, member=1)
        with self.assertRaisesRegex(TaskReviewError, 'WORK_BASIS_NOT_FOUND'):
            self.call(req.model_copy(update={'previous_basis_id': uuid4()}))
        self.files['other.txt'] = ('100644', b'concurrent')
        with self.assertRaisesRegex(TaskReviewError, 'HANDOFF_CHANGED'):
            self.call(req)
        self.db.get(m.WorkWorkspaceRevision, self.args.workspace).generation = 2
        self.db.commit()
        with self.assertRaisesRegex(TaskReviewError, 'WORK_BASIS_REVOKED'):
            self.call(req)
        self.adapter.initialize_handoff.assert_not_called()
        self.check_preserved()
