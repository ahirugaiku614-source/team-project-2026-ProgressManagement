"""実環境とは接続せず、合成API・一時Git・SQLiteでローカル取込を確認する。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import test_work_environment as fixtures
from app import models
from app.local_files import check_path, merge_selection, selection, text, validate_saved
from app.review_git import ReviewLimit
from app.saved_work_handoff import _manifest
from app.task_review import TaskReviewError
from app.work_environment import SnapshotEditingSessions
from app.workspace_provisioner import WorkspaceProvisioner, ProvisioningPolicy


class LocalBounds(unittest.TestCase):
    def test_names_and_content(self):
        for name in ('../x.txt', '/x.txt', 'C:/x.txt', 'x\\y.txt', 'a%2fb.txt', '.git/config.txt',
                     '.env', 'node_modules/x.js', 'COM1.txt', 'api.token.json', 'a.zip', 'k.pem'):
            with self.subTest(path=name), self.assertRaises(TaskReviewError):
                check_path(name)
        for body in (b'PK\x03\x04fake', b'\x00', b'\xff', b'password=sample', b'-----BEGIN PRIVATE KEY-----'):
            with self.assertRaises(TaskReviewError):
                text(body)

    def test_limits_modes_and_aliases(self):
        with self.assertRaises(ReviewLimit):
            text(b'a' * (1024**2 + 1))
        with self.assertRaises(ReviewLimit):
            validate_saved({f'{n}.txt': ('100644', b'x' * 1024**2) for n in range(11)})
        with self.assertRaises(ReviewLimit):
            merge_selection({}, {}, {'x.txt': b'x' * 300000})
        with self.assertRaises(ReviewLimit):
            selection(SimpleNamespace(files=[], deletions=['x.txt'] * 1001))
        with self.assertRaises(TaskReviewError):
            validate_saved({'x.txt': ('120000', b'link')})
        with self.assertRaises(TaskReviewError):
            merge_selection({}, {}, {'A/x.txt': b'x', 'a/y.txt': b'y'})

    def test_unicode_windows_and_duplicate_paths(self):
        for path in ('bad.lnk.txt', 'link.symlink.txt', 'backup.ZST.txt', 'disk.iso.md',
                     'saved.tar.gz.txt', 'source.env.js', 'x.url.json', 'ＣＯＮ.txt',
                     'con .txt', 'a\u202etxt.js', 'フォルタ\u3099/a.txt', 'x/../s.py',
                     'a%2f..%2fmain.js', 'a.txt:stream.txt', 'main/SECRET.txt', '.ssh/key.txt'):
            with self.subTest(path=path), self.assertRaises(TaskReviewError):
                check_path(path)
        file = SimpleNamespace(path='A.txt', content='text')
        for files, deleted in (([file, file], []), ([file], ['A.txt']), ([file], ['a.txt']),
                               ([], ['a.txt', 'a.txt']), ([file], ['A.txt/x.md'])):
            with self.assertRaises(TaskReviewError):
                selection(SimpleNamespace(files=files, deletions=deleted))
        for data in (b'PK\x05\x06', b'Rar!abc', b'\x7f', b'A' * 257 + b'ustar', b'a\xe2\x80\xaeb'):
            with self.assertRaises(TaskReviewError):
                text(data)
        with self.assertRaises(TaskReviewError):
            merge_selection({}, {}, {'never-exported.txt': None})
        with self.assertRaises(ReviewLimit):
            selection(SimpleNamespace(files=[
                SimpleNamespace(path=f'{i}.txt', content='a' * 1024**2) for i in range(11)], deletions=[]))

    def test_three_way_preserves_omitted_and_concurrent_changes(self):
        original = {'one.txt': ('100644', b'before'), 'two.txt': ('100644', b'old')}
        saved = dict(original, **{'one.txt': ('100644', b'current')})
        with self.assertRaises(TaskReviewError):
            merge_selection(_manifest(original), saved, {'one.txt': b'conflict'})
        result, preview = merge_selection(_manifest(original), saved, {'one.txt': b'before', 'a.txt': b'added'})
        self.assertEqual(result, dict(saved, **{'a.txt': ('100644', b'added')}))
        self.assertEqual(preview['changes'], [{'path': 'a.txt', 'action': 'add'}])


class LocalFilesAPI(unittest.TestCase):
    env = fixtures.EnvironmentTests
    setUpClass = env.__dict__['setUpClass']
    tearDownClass = env.__dict__['tearDownClass']
    tearDown = env.tearDown
    headers = staticmethod(env.headers)
    decode_token = staticmethod(env.decode_token)
    register = env.register
    capture = env.capture
    start = env.start
    request = env.request
    preview = env.preview

    def setUp(self):
        guard = patch.object(self.main.app.state, 'has_provisioning_runner', True, create=True)
        guard.start()
        self.addCleanup(guard.stop)
        self.env.setUp(self)
        self.old = self.start()
        self.runtime.sessions = SnapshotEditingSessions(self.db)
        sid = self.runtime.sessions.open(self.member, self.old)['session_id']
        self.runtime.provisioner = WorkspaceProvisioner(Mock(), asynchronous=True)
        self.runtime.provisioner.policy = ProvisioningPolicy(max_total=1, max_per_member=1, max_retained=2)
        self.saved = {'main.txt': ('100755', b'base')}
        self.workspaces.saved_snapshot = lambda *_: dict(self.saved)
        self.init = Mock(side_effect=lambda t, b, bid, *_: self.workspaces.initialize(t, b, bid))
        self.workspaces.initialize_handoff = self.init
        self.scope = dict(previous_basis_id=self.old.id, session_id=sid)

    def local(self, kind, body, whom='member', origin='http://localhost'):
        return self.client.post(self.url + '/environment/local-' + kind, json=body,
                                headers={**self.headers(whom), 'origin': origin, 'host': 'localhost'})

    def prepare(self, delete=False):
        response = self.local('export', self.scope)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        export = response.json()
        self.assertEqual([r['path'] for r in export['files']], ['main.txt'])
        body = dict(self.scope, export_id=export['export_id'], files=[dict(path='index.html', content='例')],
                    deletions=['main.txt'] if delete else [])
        preview = self.local('preview', body)
        self.assertEqual(preview.status_code, 200, preview.text)
        return dict(body, request_id=str(uuid4()), handoff_digest=preview.json()['handoff_digest'])

    def test_isolated_workspace_and_duplicate(self):
        body = self.prepare()
        response = self.local('import', body)
        self.assertEqual(response.status_code, 200, response.text)
        new = self.db.get(models.WorkBasis, response.json()['basis_id'])
        self.assertNotEqual(new.workspace_id, self.old.workspace_id)
        self.assertEqual(new.base_commit, self.base)
        self.assertEqual(self.local('import', body).json()['basis_id'], new.id)
        self.assertEqual(self.local('import', dict(body, files=[], deletions=['main.txt'])).status_code, 409)
        self.init.assert_called_once()
        self.assertEqual(self.db.query(models.TaskSubmission).count(), 0)
        self.assertEqual(self.db.query(models.ChangeRequest).count(), 0)
        self.assertEqual(self.init.call_args.args[3], {**self.base_files, self.prefix + 'index.html': ('100644', '例'.encode())})
        self.assertEqual(self.saved, {'main.txt': ('100755', b'base')})
        self.assert_formal_diff(new)

    def assert_formal_diff(self, basis):
        """新環境に渡した実データを合成Collectorで固定し、既存の正式差分APIと照合する。"""
        from app.submission_authorization import authorized_rpc_provider, CollectorAuthorizationVerifier
        from app.submission_rpc import RPCKeys, CollectorRPCServer, MemoryReplayLedger
        from app.submission_git import GitSnapshotStore
        from app.submission_provider import get_submission_provider
        from app.task_review_api import get_review_sessions
        from app.submission_scope import SubmissionTarget
        from app.submission_collection import excluded
        sid = self.trusted_sessions.open(self.member, basis)['session_id']
        self.workspaces.sessions[sid] = (basis.id, basis.workspace_id, basis.source_generation)
        self.main.app.dependency_overrides[get_review_sessions] = lambda: self.trusted_sessions
        target = SubmissionTarget(basis.team_id, basis.project_id, basis.task_id, basis.member_id, basis.folder_path)
        keys = RPCKeys(b'x' * 32, b'y' * 32)
        signing = b'z' * 32
        files = {p[len(self.prefix):]: ('100644', data) for p, (_, data) in self.init.call_args.args[3].items()
                 if p.startswith(self.prefix) and not any(excluded(part) for part in p.split('/'))}
        verifier = CollectorAuthorizationVerifier(signing, 'demo', target, 1, sessions=self.trusted_sessions)
        rpc = CollectorRPCServer(keys, MemoryReplayLedger(), {target: (1, lambda *_: files)}, verifier)
        transport = SimpleNamespace(exchange=lambda frame, **kwargs: rpc.handle(frame))
        provider = authorized_rpc_provider(self.db, self.member, rpc_keys=keys, authorization_key=signing,
            collector_id='demo', target=target, generation=1, store=GitSnapshotStore(self.git.session),
            transport=transport, sessions=self.trusted_sessions, ledger=MemoryReplayLedger())
        self.main.app.dependency_overrides[get_submission_provider] = lambda: provider
        base = self.url.removesuffix('/work-bases')
        permit = self.client.post(base + '/submission-permits', json={'editing_session_id': sid},
                                  headers=self.headers('member')).json()['permit']
        captured = self.request('POST', '/' + basis.id + '/collections', {'request_id': str(uuid4()),
                                'editing_session_id': sid, 'permit': permit, 'has_unsaved_changes': False})
        self.assertEqual(captured.status_code, 202)
        preview = self.preview(basis, {'submission_id': captured.json()['submission_id'], 'title': 'テスト'})
        self.assertEqual([(f['path'], f['change']) for f in preview['diff']['files']],
                         [(self.prefix + 'index.html', 'A')])
        self.assertEqual(self.db.query(models.ChangeRequest).count(), 0)

    def test_explicit_deletion_requires_formal_deletion_intent(self):
        response = self.local('import', self.prepare(delete=True))
        new = self.db.get(models.WorkBasis, response.json()['basis_id'])
        self.assertNotIn(self.prefix + 'main.txt', self.init.call_args.args[3])
        row = self.capture(new, {'index.html': ('100644', '例'.encode())})
        candidates = self.service.deletion_candidates(self.member, new.id)
        self.assertTrue(candidates)
        payload = {'submission_id': row.id, 'title': 'テスト'}
        self.assertEqual(self.request('POST', '/' + new.id + '/preview', payload).status_code, 409)
        intent = self.service.confirm_deletion(self.member, new.id, row.id, next(iter(candidates)), str(uuid4()))
        preview = self.preview(new, dict(payload, deletion_ids=[intent.id]))
        self.assertEqual({item['change'] for item in preview['diff']['files']}, {'A', 'D'})
        self.assertEqual(self.db.query(models.ChangeRequest).count(), 0)

    def test_divergent_shared_change_blocks_restore_and_delete(self):
        files = {**self.base_files, self.prefix + 'main.txt': ('100755', b'Z'),
                 self.prefix + 'new.txt': ('100644', b'Z')}
        head = self.git.run('commit-tree', self.git.tree(files), '-p', self.base, data=b'advance').decode().strip()
        self.git.run('update-ref', 'refs/heads/main', head, self.base)
        for path, delta, deleted in [('main.txt', 'base', []), ('new.txt', None, ['new.txt'])]:
            with self.subTest(path=path):
                # 他方の変更による競合判定に隠れないよう、片方ずつ変更する。
                self.saved = {'main.txt': ('100755', b'Z'), 'new.txt': ('100644', b'Z')}
                self.saved[path] = (self.saved[path][0], b'Y')
                export = self.local('export', self.scope).json()
                selected = [{'path': path, 'content': delta}] if delta else []
                payload = dict(self.scope, export_id=export['export_id'], files=selected, deletions=deleted)
                response = self.local('preview', payload)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()['detail']['code'], 'LOCAL_CONFLICT')
        self.init.assert_not_called()

    def test_not_member_cross_origin_and_revocation(self):
        self.assertEqual(self.local('export', self.scope, origin='https://example.test').status_code, 403)
        self.assertNotEqual(self.local('export', self.scope, 'owner').status_code, 200)
        self.assertNotEqual(self.local('export', dict(self.scope, session_id=str(uuid4()))).status_code, 200)
        self.assertFalse(self.init.called)

    def test_changed_saved_head_capacity_and_bad_receipt(self):
        body = self.prepare()
        self.assertEqual(self.local('import', dict(body, export_id=str(uuid4()))).status_code, 409)
        self.saved['new.txt'] = ('100644', b'other')
        self.assertEqual(self.local('import', body).json()['detail']['code'], 'HANDOFF_CHANGED')
        del self.saved['new.txt']
        self.runtime.provisioner.policy = ProvisioningPolicy(max_total=1, max_per_member=1)
        self.assertEqual(self.local('import', body).json()['detail']['code'], 'PROVISIONING_RETAINED_CAPACITY_EXCEEDED')
        head = self.git.run('commit-tree', self.git.tree(self.base_files), '-p', self.base, data=b'advance').decode().strip()
        self.git.run('update-ref', 'refs/heads/main', head, self.base)
        self.assertEqual(self.local('import', body).json()['detail']['code'], 'HANDOFF_CHANGED')
        self.init.assert_not_called()

    def test_unknown_is_lookup_only(self):
        body = self.prepare()
        self.init.side_effect = ConnectionError()
        self.assertEqual(self.local('import', body).status_code, 503)
        for result in (self.local('import', body), self.request('GET', '/environment/requests/' + body['request_id'])):
            self.assertEqual(result.json()['state'], 'PROCESSING')
        self.assertEqual(self.local('import', dict(body, request_id=str(uuid4()))).status_code, 409)
        self.init.assert_called_once()
