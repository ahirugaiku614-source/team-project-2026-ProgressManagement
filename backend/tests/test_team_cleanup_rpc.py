import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.provisioner_rpc import RemoteProvisionerDriver, ProvisionerRPCServer, ProvisionerAuthorizationVerifier
from app.submission_provider import ProviderUnavailable
from app.submission_rpc import RPCKeys
from app.team_cleanup_runtime import WorkspaceAssets, advance
from app.team_cleanup_files import task


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'journal'
        self.spec = SimpleNamespace(member_id=2, team_id=3, project_id=4, task_id=5,
                                    workspace_id=str(uuid4()), basis_id=str(uuid4()), source_generation=1)
        self.rid, self.op = str(uuid4()), str(uuid4())
        self.assets = Mock()
        self.assets.context = {**vars(self.spec), 'request_id':self.rid, 'operation_id':self.op}
        self.assets.roots = {}
        self.assets.inspect.return_value = {'ids':{'editor':'a'*64,'collector':'b'*64}, 'roots':{},'network':None}
        self.assets.steps.return_value = ['route','stop_editor']
        self.finished = set()
        self.assets.done.side_effect = lambda step, rec: step in self.finished
        self.assets.perform.side_effect = lambda step, rec: self.finished.add(step)
        for name, mock in [('private_bytes', lambda path,limit:Path(path).read_bytes()),
                           ('save_record', lambda path,rec:path.write_text(json.dumps(rec)))]:
            stack = patch('app.team_cleanup_runtime.' + name, mock)
            stack.start()
            self.addCleanup(stack.stop)
        keys = RPCKeys(os.urandom(32), os.urandom(32))
        authorization = os.urandom(32)
        executor = SimpleNamespace(team_cleanup=lambda req: advance(self.assets, req, self.path))
        server = ProvisionerRPCServer(keys, ProvisionerAuthorizationVerifier(authorization), executor)
        self.driver = RemoteProvisionerDriver(keys, SimpleNamespace(exchange=server.handle), authorization)

    def call(self, action, pins=None):
        return self.driver.team_cleanup(self.spec,self.rid,self.op,action,pins)

    def test_signed_cleanup_completion_and_readonly_duplicate(self):
        first = self.call('INSPECT')
        self.assertEqual(first['state'],'PREPARED')
        self.assertEqual(self.call('APPLY',first['pins'])['state'],'COMPLETE')
        for operation in ('STATUS','APPLY'):
            self.assertEqual(self.call(operation,first['pins'])['state'],'COMPLETE')
        self.assertEqual(self.assets.perform.call_count,2)

    def test_lost_reply_does_not_repeat_uncertain_step(self):
        pins = self.call('INSPECT')['pins']
        self.assets.perform.side_effect = ProviderUnavailable('Timed out')
        with self.assertRaises(ProviderUnavailable): self.call('APPLY',pins)
        self.assertEqual(self.call('STATUS',pins)['state'],'UNKNOWN')
        self.assertEqual(self.call('APPLY',pins)['state'],'UNKNOWN')
        self.assets.perform.assert_called_once()
        self.finished.add('route')
        self.assertEqual(self.call('STATUS',pins)['state'],'IN_PROGRESS')
        self.assets.perform.side_effect = lambda step, rec: self.finished.add(step)
        self.assertEqual(self.call('APPLY',pins)['state'],'COMPLETE')
        self.assertEqual(self.assets.perform.call_count,2)

    def test_pin_and_operation_mismatch_refused(self):
        pins = self.call('INSPECT')['pins']
        with self.assertRaises(ProviderUnavailable):
            self.call('APPLY',dict(pins,editor_id='c'*64))
        self.assets.context = dict(self.assets.context,operation_id=str(uuid4()))
        with self.assertRaises(ProviderUnavailable):
            self.call('APPLY',pins)
        self.assets.perform.assert_not_called()

    def test_probe_is_not_accepted_as_proof_of_absence_on_daemon_failure(self):
        assets = object.__new__(WorkspaceAssets)
        assets.rt = Mock()
        assets.rt._run_docker.side_effect = ProviderUnavailable('Daemon unavailable')
        assets.names = {'editor':'editor-a'}
        with self.assertRaises(ProviderUnavailable):
            assets.container('editor', self.assets.inspect.return_value)

    def test_another_containers_target_mount_blocks_even_for_trusted_management(self):
        assets = object.__new__(WorkspaceAssets)
        assets.rt, assets.ws = Mock(), self.spec.workspace_id
        root = Path('/managed')
        assets.roots = dict.fromkeys(('workspace','runtime','collector','manifest'),root)
        foreign = 'f'*64
        assets.rt.settings = {'team_cleanup_management_containers':[foreign]}
        assets.rt._run_docker.side_effect = [SimpleNamespace(stdout=foreign), SimpleNamespace(
            stdout=foreign+' '+json.dumps([{'Type':'bind','Source':str(root / ('w-'+assets.ws))}]))]
        with self.assertRaises(ProviderUnavailable): assets.verify_consumers(self.assets.inspect.return_value)


@unittest.skipUnless(os.path.exists('/proc/self/fdinfo') and hasattr(os, 'O_PATH'), 'Linux descriptor mount checks')
class DirectoryCleanupTests(unittest.TestCase):
    def test_exact_directory_only_and_inode_replacement_refused(self):
        with TemporaryDirectory() as d:
            root = Path(d); ws = str(uuid4()); target = root / ('w-' + ws); target.mkdir()
            outside = root / 'other'; outside.mkdir(); sentinel = outside / 'file'; sentinel.write_text('kept')
            (target / 'outside').symlink_to(outside, target_is_directory=True)
            req = {'action':'inspect','kind':'workspace','context':{'workspace_id':ws}}
            pin = task(root, req)
            target.rename(root/'original');target.mkdir()
            with self.assertRaises(ValueError): task(root, dict(req,action='erase',pin=pin))
            target.rmdir(); (root/'original').rename(target)
            task(root,dict(req,action='erase',pin=pin))
            self.assertIsNone(task(root,req)); self.assertEqual(sentinel.read_text(),'kept')
