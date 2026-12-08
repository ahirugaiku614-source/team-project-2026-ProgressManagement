"""承認済み合成PostgreSQL専用。ランダムschema内で005～010と重複受付を実証する。

WindowsでURLを設定しなければ接続しない。専用DB名のprefixも確認する。
実DB・既存schemaへ移行しない。今回これらのネイティブ試験は未実行。
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import threading
import sys
import tempfile
import unittest
from uuid import uuid4


@unittest.skipUnless(os.environ.get('STAGE10_SYNTHETIC_POSTGRES') == 'approved'
                     and os.environ.get('PROJECT_TEST_DATABASE_URL'),
                     'Requires approved isolated synthetic PostgreSQL')
class MigrationAndConcurrencyTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.engine import make_url
        from app import models
        url = make_url(os.environ['PROJECT_TEST_DATABASE_URL'])
        self.assertEqual(url.get_backend_name(), 'postgresql')
        self.assertTrue((url.database or '').startswith('stage10_synthetic_'))
        self.engine = create_engine(url, pool_size=3)
        self.addCleanup(self.engine.dispose)
        self.schema = 'stage10b_' + uuid4().hex
        self.text = text
        with self.engine.begin() as db:
            db.execute(text('CREATE SCHEMA ' + self.schema))
        self.addCleanup(self.drop_own_schema)
        scripts = sorted((Path(__file__).parents[1] / 'migrations').glob('*.sql'))
        self.scripts = [p for p in scripts if 5 <= int(p.name[:3]) <= 11]
        self.assertEqual([int(p.name[:3]) for p in self.scripts], list(range(5, 12)))
        added = set()
        for script in self.scripts:
            added.update(re.findall(r'CREATE TABLE\s+(\w+)', script.read_text(encoding='utf-8'), re.I))
        with self.engine.begin() as db:
            db.execute(text('SET LOCAL search_path TO ' + self.schema))
            models.Base.metadata.create_all(
                db,
                tables=[
                    t for t in models.Base.metadata.sorted_tables
                    if t.name not in added and t.name != 'work_workspace_provisionings'
                ],
            )
            db.execute(text("INSERT INTO users(id,firebase_uid,email,name) VALUES(1,'synthetic-stage10b','member@example.invalid','synthetic')"))
        # SQL自身のBEGIN/COMMITを維持する。search_pathはこの専用接続だけに固定。
        raw = self.engine.raw_connection()
        try:
            with raw.cursor() as cursor:
                cursor.execute('SET search_path TO ' + self.schema)
                cursor.execute("SET lock_timeout TO '3s'")
                cursor.execute("SET statement_timeout TO '8s'")
                raw.commit()
                for script in self.scripts:
                    cursor.execute(script.read_text(encoding='utf-8'))
                    raw.commit()
        finally:
            raw.close()

    def drop_own_schema(self):
        # 自分がこの試験で作ったUUID付きschemaだけを破棄する。
        self.assertRegex(self.schema, r'^stage10b_[0-9a-f]{32}$')
        with self.engine.begin() as db:
            db.execute(self.text('DROP SCHEMA ' + self.schema + ' CASCADE'))

    @unittest.skipUnless(sys.platform=='linux','Requires Linux Git locks and isolated PostgreSQL')
    def test_real_db_git_opposite_order_exits_without_deadlock(self):
        """実DB行ロックと実Gitロックを逆順に保持し、Git側が待たずに拒否することを検証。"""
        from app.project_storage import ProjectStorage,StorageUnavailable
        from app.review_git import ReviewGit
        with tempfile.TemporaryDirectory() as directory:
            storage=ProjectStorage(str(Path(directory)/'storage'));storage.initialize(1,1)
            git_locked=threading.Event();probe=threading.Event();completed=threading.Event();failures=[]
            def git_then_db():
                try:
                    with ReviewGit(storage).session(1):
                        git_locked.set()
                        if not probe.wait(3):raise AssertionError('Test synchronization timeout')
                        with self.engine.begin() as db:
                            db.execute(self.text('SET LOCAL search_path TO '+self.schema))
                            db.execute(self.text("SET LOCAL lock_timeout TO '2s'"))
                            db.execute(self.text('SELECT id FROM users WHERE id=1 FOR UPDATE'))
                    completed.set()
                except Exception as error:failures.append(type(error).__name__)
            thread=threading.Thread(target=git_then_db,daemon=True);thread.start()
            self.assertTrue(git_locked.wait(3))
            try:
                with self.engine.begin() as db:
                    db.execute(self.text('SET LOCAL search_path TO '+self.schema))
                    db.execute(self.text("SET LOCAL lock_timeout TO '2s'"))
                    db.execute(self.text('SELECT id FROM users WHERE id=1 FOR UPDATE'))
                    probe.set()
                    # DBを保持したままGitを待たない。拒否後にDBを解放して相手を進める。
                    with self.assertRaises(StorageUnavailable):
                        with ReviewGit(storage).session(1):pass
            finally:
                probe.set();thread.join(5)
            self.assertFalse(thread.is_alive());self.assertEqual(failures,[]);self.assertTrue(completed.is_set())

    def test_chain_preserves_user_and_adds_initialization_binding(self):
        from sqlalchemy import inspect
        with self.engine.connect() as db:
            db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            self.assertEqual(db.execute(self.text('SELECT firebase_uid FROM users WHERE id=1')).scalar_one(), 'synthetic-stage10b')
            columns = {c['name']: c for c in inspect(db).get_columns('work_environment_operations', schema=self.schema)}
            self.assertTrue(columns['base_commit']['nullable'])
            self.assertTrue(inspect(db).has_table('task_review_conversions', schema=self.schema))

    def test_parallel_same_request_is_admitted_once(self):
        from sqlalchemy.exc import IntegrityError
        request = str(uuid4()); barrier = threading.Barrier(2)
        def insert():
            try:
                with self.engine.begin() as db:
                    db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                    db.execute(self.text("SET LOCAL lock_timeout TO '3s'"))
                    db.execute(self.text("SET LOCAL statement_timeout TO '8s'"))
                    barrier.wait(timeout=5)
                    db.execute(self.text("INSERT INTO work_environment_operations(id,request_id,member_id,team_id,project_id,task_id,state) VALUES(:id,:request,1,1,1,1,'PROCESSING')"), {'id': str(uuid4()), 'request': request})
                return 'ADMITTED'
            except IntegrityError:
                return 'DUPLICATE'
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: insert(), range(2)))
        self.assertCountEqual(results, ['ADMITTED', 'DUPLICATE'])
        with self.engine.connect() as db:
            db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            self.assertEqual(db.execute(self.text('SELECT count(*) FROM work_environment_operations WHERE request_id=:request'), {'request': request}).scalar_one(), 1)

    def seed_read_gate_target(self, *, with_session=False):
        from datetime import datetime, timedelta
        from sqlalchemy.orm import Session
        from app import models

        workspace_id = str(uuid4())
        session_id = str(uuid4())
        basis_id = str(uuid4())
        db = Session(self.engine)
        try:
            db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            db.add(models.Team(id=1, name='synthetic team', invite_code='stage10b-' + uuid4().hex))
            db.flush()
            db.add(models.Project(id=1, name='synthetic project', team_id=1, created_by=1))
            db.add(models.TeamMember(id=1, team_id=1, user_id=1, role='member'))
            db.flush()
            db.add(models.Task(id=1, title='synthetic task', user_id=1, team_id=1,
                               assignee_id=1, status=models.TaskStatus.TODO))
            db.flush()
            db.add(models.TaskSubmissionTarget(task_id=1, project_id=1, student_id=1,
                                               folder_path='src', registered_by=1))
            db.flush()
            if with_session:
                now = datetime.utcnow()
                db.add(models.WorkBasis(
                    id=basis_id, member_id=1, team_id=1, project_id=1, task_id=1,
                    workspace_id=workspace_id, source_generation=1, folder_path='src',
                    binding_version='stage10b-test', base_commit='0' * 40,
                    policy_version=1, created_at=now, state='ACTIVE'))
                db.flush()
                db.add(models.WorkEditingSession(
                    id=session_id, basis_id=basis_id, member_id=1,
                    capture_policy='SAVED_SNAPSHOT_V1',
                    expires_at=now + timedelta(minutes=5)))
                db.add(models.WorkWorkspaceRevision(workspace_id=workspace_id, generation=1))
                db.flush()
                db.add(models.WorkEditorAccess(
                    token_digest='a' * 64, session_id=session_id, workspace_id=workspace_id,
                    expires_at=now + timedelta(minutes=1)))
            db.commit()
        finally:
            db.close()
        return workspace_id, session_id

    def test_current_read_locks_allow_gate_but_block_writer_until_rollback(self):
        from sqlalchemy.exc import DBAPIError
        from sqlalchemy.orm import Session
        from app import models
        from app.submissions import lock_target_readonly

        self.seed_read_gate_target()
        current = Session(self.engine)
        gate = Session(self.engine)
        writer = Session(self.engine)
        try:
            for db in (current, gate, writer):
                db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            actor = current.get(models.User, 1)
            self.assertEqual(lock_target_readonly(current, actor, 1, 1, 1).folder_path, 'src')
            gate_actor = gate.get(models.User, 1)
            self.assertEqual(lock_target_readonly(gate, gate_actor, 1, 1, 1).folder_path, 'src')
            gate.rollback()
            writer.execute(self.text("SET LOCAL lock_timeout TO '100ms'"))
            with self.assertRaises(DBAPIError):
                writer.execute(self.text('UPDATE projects SET name=name WHERE id=1'))
            writer.rollback()
            current.rollback()
            writer.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            writer.execute(self.text('UPDATE projects SET name=name WHERE id=1'))
            writer.rollback()
        finally:
            current.close()
            gate.close()
            writer.close()

    def test_readonly_target_preserves_membership_denial_before_missing_project(self):
        from sqlalchemy.orm import Session
        from app import models
        from app.submission_scope import TargetForbidden
        from app.submissions import lock_target_readonly

        self.seed_read_gate_target()
        db = Session(self.engine)
        try:
            db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            actor = db.get(models.User, 1)
            with self.assertRaises(TargetForbidden):
                lock_target_readonly(db, actor, 2, 2, 2)
        finally:
            db.rollback()
            db.close()

    def test_readonly_gate_locks_in_order_and_does_not_deadlock_with_writer(self):
        import time
        from sqlalchemy.exc import DBAPIError
        from sqlalchemy.orm import Session
        from app import models
        from app.submissions import lock_target_readonly

        self.seed_read_gate_target()
        writer_has_project = threading.Event()
        release_writer = threading.Event()

        def writer():
            db = Session(self.engine)
            try:
                db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                db.execute(self.text("SET LOCAL lock_timeout TO '3s'"))
                db.execute(self.text('SELECT id FROM projects WHERE id=1 FOR UPDATE'))
                writer_has_project.set()
                if not release_writer.wait(3):
                    raise AssertionError('Writer synchronization timed out')
                db.execute(self.text('SELECT id FROM team_members WHERE team_id=1 AND user_id=1 FOR UPDATE'))
                db.execute(self.text('SELECT id FROM tasks WHERE id=1 FOR UPDATE'))
                db.execute(self.text('SELECT task_id FROM task_submission_targets WHERE task_id=1 FOR UPDATE'))
                db.rollback()
                return 'writer_done'
            finally:
                db.rollback()
                db.close()

        def gate():
            db = Session(self.engine)
            try:
                db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                actor = db.get(models.User, 1)
                result = lock_target_readonly(db, actor, 1, 1, 1)
                db.rollback()
                return result.folder_path
            finally:
                db.rollback()
                db.close()

        gate_future = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            writer_future = pool.submit(writer)
            try:
                self.assertTrue(writer_has_project.wait(3))
                gate_future = pool.submit(gate)
                waiting = False
                for _ in range(150):
                    with self.engine.connect() as probe:
                        probe.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                        waiting = probe.execute(self.text("""
                            SELECT count(*) > 0
                            FROM pg_stat_activity
                            WHERE wait_event_type = 'Lock'
                              AND query LIKE '%editor_gate_ordered_shared_locks%'
                        """)).scalar_one()
                    if waiting:
                        break
                    if gate_future.done():
                        break
                    time.sleep(0.02)
                self.assertTrue(waiting, 'Gate did not wait for the first Project lock')
                with self.engine.connect() as probe:
                    probe.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                    probe.execute(self.text("SET LOCAL lock_timeout TO '100ms'"))
                    try:
                        probe.execute(self.text('UPDATE team_members SET role=role WHERE id=1'))
                        probe.execute(self.text('UPDATE tasks SET title=title WHERE id=1'))
                        probe.execute(self.text('UPDATE task_submission_targets SET folder_path=folder_path WHERE task_id=1'))
                    except DBAPIError as error:
                        self.fail('Gate acquired a later shared lock before Project: ' + type(error).__name__)
                    finally:
                        probe.rollback()
            finally:
                release_writer.set()
            self.assertEqual(writer_future.result(timeout=3), 'writer_done')
            self.assertIsNotNone(gate_future)
            self.assertEqual(gate_future.result(timeout=3), 'src')

    def test_readonly_gate_allows_parallel_readers_and_denies_revoked_session(self):
        from datetime import datetime
        from sqlalchemy.orm import Session
        from app import models
        from app.submission_provider import ProviderUnavailable
        from app.submissions import lock_target_readonly
        from app.work_environment import SnapshotEditingSessions

        workspace_id, session_id = self.seed_read_gate_target(with_session=True)
        barrier = threading.Barrier(2)

        def reader():
            db = Session(self.engine)
            try:
                db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                actor = db.get(models.User, 1)
                barrier.wait(timeout=3)
                result = lock_target_readonly(db, actor, 1, 1, 1)
                db.rollback()
                return result.folder_path
            finally:
                db.rollback()
                db.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda _: reader(), range(2))), ['src', 'src'])

        db = Session(self.engine)
        try:
            verifier = SnapshotEditingSessions(db)
            verifier.target_locker = lock_target_readonly

            def authorize():
                db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                access = db.get(models.WorkEditorAccess, 'a' * 64)
                if access is None:
                    self.fail('Synthetic editor access is missing')
                self.assertEqual(access.workspace_id, workspace_id)
                self.assertGreater(access.expires_at, datetime.utcnow())
                session = db.get(models.WorkEditingSession, access.session_id)
                if session is None:
                    self.fail('Synthetic editing session is missing')
                basis = db.get(models.WorkBasis, session.basis_id)
                actor = db.get(models.User, session.member_id)
                if basis is None or actor is None:
                    self.fail('Synthetic authorization records are incomplete')
                return verifier.verify_workspace(
                    workspace_id, session.id, records=(session, basis, actor))

            self.assertEqual(authorize().session_id, session_id)
            db.get(models.WorkEditingSession, session_id).revoked_at = datetime.utcnow()
            db.commit()
            with self.assertRaises(ProviderUnavailable):
                authorize()
        finally:
            db.rollback()
            db.close()

    def test_gate_waiting_for_writer_rechecks_committed_revocation(self):
        import queue
        import time
        from sqlalchemy.orm import Session
        from app import models
        from app.submission_provider import ProviderUnavailable
        from app.submissions import lock_target_readonly
        from app.work_environment import SnapshotEditingSessions

        workspace_id, session_id = self.seed_read_gate_target(with_session=True)
        reader_pid = queue.Queue()
        writer = Session(self.engine)
        try:
            writer.execute(self.text('SET LOCAL search_path TO ' + self.schema))
            writer_pid = writer.execute(self.text('SELECT pg_backend_pid()')).scalar_one()
            writer.execute(self.text('SELECT id FROM projects WHERE id=1 FOR UPDATE'))
            writer.execute(self.text(
                'UPDATE work_editing_sessions SET revoked_at=now() WHERE id=:session'),
                {'session': session_id})

            def authorize():
                db = Session(self.engine)
                try:
                    db.execute(self.text('SET LOCAL search_path TO ' + self.schema))
                    pid = db.execute(self.text('SELECT pg_backend_pid()')).scalar_one()
                    session = db.get(models.WorkEditingSession, session_id)
                    basis = db.get(models.WorkBasis, session.basis_id)
                    actor = db.get(models.User, session.member_id)
                    self.assertIsNone(session.revoked_at)
                    verifier = SnapshotEditingSessions(db)
                    verifier.target_locker = lock_target_readonly
                    reader_pid.put(pid)
                    with self.assertRaises(ProviderUnavailable):
                        verifier.verify_workspace(workspace_id, session_id, records=(session, basis, actor))
                finally:
                    db.rollback()
                    db.close()

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(authorize)
                pid = reader_pid.get(timeout=3)
                blocked = False
                try:
                    for _ in range(150):
                        with self.engine.connect() as probe:
                            blocked = probe.execute(self.text(
                                'SELECT :writer = ANY(pg_blocking_pids(:reader))'),
                                {'writer': writer_pid, 'reader': pid}).scalar_one()
                        if blocked or future.done():
                            break
                        time.sleep(0.02)
                    self.assertTrue(blocked, 'Gate did not wait for the revoking writer')
                    writer.commit()
                finally:
                    writer.rollback()
                future.result(timeout=3)
        finally:
            writer.rollback()
            writer.close()

    def test_collection_rpc_does_not_hold_authorization_locks(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
        from datetime import datetime, timedelta
        from types import SimpleNamespace
        from sqlalchemy import event
        from sqlalchemy.orm import Session
        from app import models
        from app.submissions import lock_target_readonly, submit, token_digest
        from app.submission_provider import SubmissionSnapshot

        workspace_id, session_id = self.seed_read_gate_target(with_session=True)

        def set_test_search_path(connection):
            connection.exec_driver_sql('SET LOCAL search_path TO ' + self.schema)

        event.listen(self.engine, 'begin', set_test_search_path)
        self.addCleanup(event.remove, self.engine, 'begin', set_test_search_path)

        permit_token = 'b' * 43
        now = datetime.utcnow()
        with Session(self.engine) as db:
            db.add(models.SubmissionPermit(
                id=str(uuid4()), token_digest=token_digest(permit_token),
                student_id=1, team_id=1, project_id=1, task_id=1,
                editing_session_id=session_id, folder_path='src', purpose='TASK_SUBMISSION',
                created_at=now, expires_at=now + timedelta(seconds=120)))
            db.commit()

        collecting = threading.Event()
        release_collection = threading.Event()

        class BlockingProvider:
            def ensure_ready(self):
                pass

            def collect(self, request):
                collecting.set()
                if not release_collection.wait(8):
                    raise TimeoutError('Synthetic collector release timeout')
                return SubmissionSnapshot(
                    request.submission_id, request.target, request.editing_session_id,
                    'refs/task-submissions/' + request.submission_id, 'a' * 40, 1, 1, True)

            def verify_collection(self, request, receipt):
                return None

            def verify(self, request, receipt):
                return None

        provider = BlockingProvider()
        request_id = str(uuid4())

        def collect():
            with Session(self.engine) as db:
                actor = db.get(models.User, 1)
                payload = SimpleNamespace(permit=permit_token, request_id=request_id,
                                          editing_session_id=session_id)

                def bind_collection(submission_id):
                    basis = db.query(models.WorkBasis).filter_by(workspace_id=workspace_id).one()
                    db.add(models.WorkCaptureBinding(
                        submission_id=submission_id, basis_id=basis.id,
                        workspace_id=basis.workspace_id, source_generation=basis.source_generation,
                        editing_session_id=session_id))
                    db.commit()

                result, _ = submit(db, actor, 1, 1, 1, payload, provider,
                                   before_collect=bind_collection)
                return result['state'], result['id']

        def authorize():
            with Session(self.engine) as db:
                actor = db.get(models.User, 1)
                target = lock_target_readonly(db, actor, 1, 1, 1)
                db.rollback()
                return target.folder_path

        gate_timed_out = False
        gate_future = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            collection_future = pool.submit(collect)
            try:
                self.assertTrue(collecting.wait(5), 'Collection did not enter the provider')
                gate_future = pool.submit(authorize)
                try:
                    self.assertEqual(gate_future.result(timeout=3), 'src')
                except FutureTimeout:
                    gate_timed_out = True
            finally:
                release_collection.set()
            collection_state, submission_id = collection_future.result(timeout=10)
            self.assertEqual(collection_state, 'SUBMITTED')
            self.assertIsNotNone(gate_future)
            self.assertEqual(gate_future.result(timeout=10), 'src')
        with Session(self.engine) as db:
            binding = db.get(models.WorkCaptureBinding, submission_id)
            self.assertIsNotNone(binding)
            self.assertEqual(binding.workspace_id, workspace_id)
        self.assertFalse(gate_timed_out, 'Authorization waited for the external collection RPC')
