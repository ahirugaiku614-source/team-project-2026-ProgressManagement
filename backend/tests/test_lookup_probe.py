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
