import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.lookup_probe import ProbeProcess, ProviderUnavailable


class IdentityTests(TestCase):
    def setUp(self):
        self.pin = ['a'*64, 'boot', 42, 0]
        self.rt = Mock(readiness_client_container='trial')
        self.probe = ProbeProcess(self.pin)

    def test_identity_drift_before_first_use(self):
        with patch('app.lookup_probe.subprocess.Popen') as spawn:
            for key, value in [('Id','b'*64), ('Name','/other'), ('StartedAt','new'),
                               ('Pid',43), ('RestartCount',1), ('Status','exited'), ('Running',False)]:
                row = dict(Id=self.pin[0], Name='/trial', RestartCount=0,
                           State=dict(Running=True, Status='running', StartedAt='boot', Pid=42))
                (row if key in row else row['State'])[key] = value
                self.rt._run_docker.return_value = SimpleNamespace(stdout=json.dumps([row]))
                with self.assertRaises(ProviderUnavailable):
                    self.probe.check(self.rt, '', {})
            spawn.assert_not_called()

    def test_locked_or_unobservable(self):
        with self.probe.lock, self.assertRaises(ProviderUnavailable):
            self.probe.check(self.rt, '', {})
        self.rt._run_docker.side_effect = OSError()
        with self.assertRaises(ProviderUnavailable):
            self.probe.check(self.rt, '', {})

    def test_invalid_pin(self):
        for cid in ['a', 'a'*63, 'x'*64]:
            with self.assertRaises(ProviderUnavailable):
                ProbeProcess([cid, *self.pin[1:]])

    def test_collector_restart_stop_or_substitution(self):
        from app.lookup_probe import running_pair
        names = ['editor','collector']
        rows = [dict(Id=i*64, Name='/'+name, RestartCount=0,
                     State=dict(Running=True, Status='running', StartedAt='old', Pid=42))
                for i, name in zip('ab', names)]
        before = running_pair(rows,names)
        rows[1]['State']['Running'] = False
        with self.assertRaises(ProviderUnavailable):
            running_pair(rows, names)
        rows[1]['State'].update(Running=True, StartedAt='new')
        self.assertNotEqual(before, running_pair(rows,names))
        rows[1]['Id'] = rows[0]['Id']
        with self.assertRaises(ProviderUnavailable):
            running_pair(rows,names)


import sys
from unittest import skipUnless


@skipUnless(sys.platform == 'linux','Linux subprocess pipes')
class WorkerTests(TestCase):
    def setUp(self):
        import subprocess
        self.probe = ProbeProcess(['a'*64, 'boot', 42, 0])
        self.addCleanup(self.probe.close)
        self.row = dict(Id='a'*64, Name='/trial', RestartCount=0,
                        State=dict(Running=True, Status='running', StartedAt='boot', Pid=42))
        self.rt = Mock(readiness_client_container='trial',readiness_client_settings='/fixture')
        self.rt._remaining.side_effect = lambda n=5:n
        self.rt._run_docker.side_effect = lambda args:SimpleNamespace(stdout=json.dumps([self.row]))
        start = subprocess.Popen
        def local(argv,**kw):
            self.assertEqual(argv[:4],['docker','exec','-i','a'*64])
            return start([sys.executable,*argv[5:]],**kw)
        patcher = patch('app.lookup_probe.subprocess.Popen',side_effect=local)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_state_retained_and_exit(self):
        code = "assert 'state' not in globals();state=True;print('READY',end='')"
        for i in range(3):
            self.assertTrue(self.probe.check(self.rt, code, {}))
        proc = self.probe.child
        self.probe.close()
        self.assertEqual(proc.returncode,0)

    def test_abnormal_exit_restart_only_for_next_request(self):
        with self.assertRaises(ProviderUnavailable):
            self.probe.check(self.rt, 'raise RuntimeError()', {})
        self.probe.child.wait(timeout=2)
        self.assertTrue(self.probe.check(self.rt,"print('READY',end='')",{}))

    def test_invalid_reply(self):
        with self.assertRaises(ProviderUnavailable):
            self.probe.check(self.rt, "print('INVALID')", {})

    def test_timeout(self):
        self.rt._remaining.side_effect = lambda n=5:min(n,.1)
        with self.assertRaises(ProviderUnavailable):
            self.probe.check(self.rt, "import time;time.sleep(.3);print('READY',end='')", {})

    def test_restart_during_probe(self):
        def inspect(args):
            if self.probe.child:
                self.row['RestartCount'] += 1
            return SimpleNamespace(stdout=json.dumps([self.row]))
        self.rt._run_docker.side_effect = inspect
        with self.assertRaises(ProviderUnavailable):
            self.probe.check(self.rt, "print('READY',end='')", {})


class LookupRaceTests(TestCase):
    def setUp(self):
        import secrets
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from uuid import uuid4
        from app.provisioner_runtime import DockerRuntimeExecutor
        from app.provisioner_rpc import (ProvisionerRPCServer, ProvisionerAuthorizationVerifier,
                                         RemoteProvisionerDriver, ProvisionedRuntime)
        from app.submission_rpc import RPCKeys

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rt = self.rt = object.__new__(DockerRuntimeExecutor)
        rt.routes_file = Path(tmp.name) / 'routes.json'
        rt.prefix = 'lookup-test'
        rt.editor_image, rt.collector_image = 'editor-fixed', 'collector-fixed'
        rt.settings, rt.member_uids = {'default_member_uid': 2001}, {}
        rt.backend_collector_sockets_root = '/run/collector-auto'
        ws = str(uuid4())
        self.spec = SimpleNamespace(workspace_id=ws, basis_id=str(uuid4()), member_id=1,
                                    team_id=1, project_id=1, task_id=1, source_generation=1)
        names = [rt._container_name(ws), rt._collector_container_name(ws)]
        self.rows = [dict(Id=k*64, Name='/'+name, RestartCount=0,
                          State=dict(Running=True, Status='running', StartedAt='boot', Pid=41),
                          Config=dict(Image=image, User='2001:2001',
                                      Labels={'team.provisioning.binding': rt._binding(vars(self.spec))}),
                          HostConfig=dict(ReadonlyRootfs=True))
                     for k, name, image in zip('ab', names, (rt.editor_image, rt.collector_image))]
        rt._run_docker = lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(self.rows))
        upstream = f'ws://{rt._alias_name(ws)}:8080'
        rt.routes_file.write_text(json.dumps({ws: upstream}))
        self.runtime = ProvisionedRuntime(upstream, f'/run/collector-auto/{ws}/socket/collect.sock', names[0])
        rt._publish_receipt(vars(self.spec), self.runtime)
        self.proof = rt.routes_file.parent / 'provisioning-receipts' / (ws+'.json')
        keys = RPCKeys(secrets.token_bytes(32), secrets.token_bytes(32))
        auth = secrets.token_bytes(32)
        server = ProvisionerRPCServer(keys, ProvisionerAuthorizationVerifier(auth), rt)
        self.driver = RemoteProvisionerDriver(keys, SimpleNamespace(exchange=server.handle), auth)

    def exercise(self, change=None):
        for warm in (False, True):
            with self.subTest(warm=warm):
                self.rt.lookup_probe = object() if warm else None
                route = self.rt.routes_file
                original = route.read_bytes(), self.proof.read_bytes()
                calls = []
                def ready(*args):
                    calls.append(True)
                    if change:
                        change(route, self.proof)
                self.rt._await_readiness = ready
                try:
                    try:
                        result = self.driver.lookup(self.spec)
                    except ProviderUnavailable:
                        if not change:
                            raise
                        result = None
                    self.assertEqual(calls, [True])
                    self.assertEqual(result, None if change else self.runtime)
                finally:
                    route.write_bytes(original[0])
                    self.proof.write_bytes(original[1])
                    self.proof.chmod(0o600)

    def test_unchanged(self):
        self.exercise()

    def test_removed(self):
        self.exercise(lambda r, p: r.write_text('{}'))

    def test_redirect(self):
        self.exercise(lambda r, p: r.write_text(json.dumps({self.spec.workspace_id: 'ws://other:8080'})))

    def test_generation(self):
        def change(r, p):
            receipt = json.loads(p.read_bytes())
            receipt['binding'] = self.rt._binding(dict(vars(self.spec), source_generation=2))
            p.write_text(json.dumps(receipt))
        self.exercise(change)

    def test_receipt_removed(self):
        self.exercise(lambda r, p: p.unlink())

    def test_route_aba(self):
        def change(r, p):
            data = r.read_bytes()
            r.write_text('{}')
            r.write_bytes(data)
        self.exercise(change)

    def test_receipt_replaced(self):
        def change(r, p):
            tmp = p.with_suffix('.tmp')
            tmp.write_bytes(p.read_bytes())
            tmp.chmod(0o600)
            tmp.replace(p)
        self.exercise(change)

    def test_change_during_signing(self):
        from app import provisioner_rpc as rpc
        sign = rpc.pack
        self.rt._await_readiness = lambda *a: None
        for warm in (False, True):
            self.rt.lookup_probe = object() if warm else None
            for path in (self.rt.routes_file, self.proof):
                with self.subTest(warm=warm, path=path.name):
                    original = path.read_bytes()
                    def sign_then_change(*args):
                        frame = sign(*args)
                        if args[2] == rpc.RESPONSE_DOMAIN:
                            path.write_text('{}')
                        return frame
                    with patch.object(rpc, 'pack', sign_then_change), self.assertRaises(ProviderUnavailable):
                        self.driver.lookup(self.spec)
                    path.write_bytes(original)

    def test_mutation_before_start_does_not_enable_late_match(self):
        self.rt.routes_file.unlink()
        self.rt._await_readiness = Mock()
        self.assertIsNone(self.driver.lookup(self.spec))
        self.rt._await_readiness.assert_not_called()

    def test_direct_lookup_rejects_replacement(self):
        def replace(*args):
            tmp = self.rt.routes_file.with_suffix('.new')
            tmp.write_bytes(self.rt.routes_file.read_bytes())
            tmp.replace(self.rt.routes_file)
        self.rt._await_readiness = replace
        with self.assertRaises(ProviderUnavailable):
            self.rt.lookup(dict(vars(self.spec), operation='LOOKUP'))

    def test_deadline_includes_reply_and_releases_budget(self):
        clock = [10.]
        self.rt._monotonic = lambda: clock[0]
        self.rt._await_readiness = lambda *a: None
        req = dict(vars(self.spec), operation='LOOKUP')
        def late(runtime):
            clock[0] += 9
            return runtime
        with self.assertRaises(ProviderUnavailable):
            self.rt.lookup_and_reply(req, late)
        self.assertEqual(self.rt.lookup(req), self.runtime)

    def test_watch_error_or_queued_event_blocks_reply_and_closes_fd(self):
        from app import provisioner_runtime as mod
        for watch, event in ((-1, b''), (1, b'event'), (1, OSError()), (1, BlockingIOError())):
            libc = Mock()
            libc.inotify_init1.return_value = 77
            libc.inotify_add_watch.return_value = watch
            self.rt._lookup_runtime = Mock(return_value=self.runtime)
            with patch.object(mod, 'sys', platform='linux'), patch('ctypes.CDLL', return_value=libc), \
                    patch.object(mod, 'os', wraps=mod.os) as system:
                system.O_NONBLOCK, system.O_CLOEXEC = 2048, 524288
                system.close.return_value = None
                system.read.side_effect = [event]
                if isinstance(event, BlockingIOError):
                    self.assertEqual(self.rt.lookup(vars(self.spec)), self.runtime)
                else:
                    with self.assertRaises(ProviderUnavailable):
                        self.rt.lookup(vars(self.spec))
                system.close.assert_called_once_with(77)
                if watch < 0:
                    self.rt._lookup_runtime.assert_not_called()

    def test_replaced_parent_with_same_receipt(self):
        import os
        def change(r, p):
            parent = p.parent
            old = parent.with_name('old-' + str(int(bool(self.rt.lookup_probe))))
            parent.rename(old)
            parent.mkdir(mode=0o700)
            os.link(old / p.name, p)
        self.exercise(change)

    def test_inaccessible_evidence_is_not_missing(self):
        with patch.object(self.rt, '_lookup_revision', side_effect=PermissionError()), self.assertRaises(ProviderUnavailable):
            self.rt.lookup(vars(self.spec))

    def test_symlink_not_watched_as_regular_evidence(self):
        import stat
        from pathlib import Path
        original = Path.lstat
        for target in (self.rt.routes_file, self.proof, self.rt.routes_file.parent, self.proof.parent):
            def inspect(path):
                if path == target:
                    return SimpleNamespace(st_mode=stat.S_IFLNK)
                return original(path)
            with patch.object(Path, 'lstat', inspect), self.assertRaises(ProviderUnavailable):
                self.rt.lookup(vars(self.spec))
