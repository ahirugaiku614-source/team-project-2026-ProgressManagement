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

    def test_suspended_cleanup_requires_matching_signed_editor_id(self):
        pins = dict(operation_id=str(uuid4()), container_id='a'*64, files='c'*64)
        result = self.driver.team_cleanup(self.spec, self.rid, self.op, 'INSPECT', suspension=pins)
        self.assertEqual(result['state'], 'PREPARED')
        with self.assertRaises(ProviderUnavailable):
            self.driver.team_cleanup(self.spec, self.rid, self.op, 'INSPECT',
                                     suspension=dict(pins, container_id='d'*64))
        self.assets.perform.assert_not_called()

    def test_suspended_inventory_requires_clean_exit_signed_target_and_saved_files(self):
        assets = object.__new__(WorkspaceAssets)
        editor, collector = 'a'*64, 'b'*64
        assets.ws, assets.binding = self.spec.workspace_id, 'binding'
        assets.req = {'request_id':self.rid}
        assets.suspension = dict(operation_id=self.op, container_id=editor, files='c'*64)
        assets.names = {'editor':'editor', 'collector':'collector'}
        assets.files, assets.roots, assets.personal = (), {}, False
        assets.verify_consumers, assets.evidence = Mock(), Mock()
        assets.rt = Mock(static_routes={}, routes_file=self.path)
        assets.rt._check_recovery_containers.return_value = editor, collector
        record = dict(state='SUSPENDED', collector_id=collector, context=dict(
            **assets.suspension, binding=assets.binding, request_id=self.rid, credential=None))
        rows = [dict(Id=cid, Name='/'+role, Config={'Labels':{'team.provisioning.binding':assets.binding}})
                for role,cid in zip(assets.names, (editor, collector))]
        rows[0]['State'] = dict(Status='exited', Running=False, ExitCode=0, Error='', OOMKilled=False)
        assets.rt._run_docker.side_effect = lambda args: SimpleNamespace(
            stdout=json.dumps(rows if args[0]=='inspect' else [{'Id':'sha256:'+'f'*64}]))
        with patch('app.team_cleanup_runtime.private_bytes', side_effect=lambda *_: json.dumps(record)), \
                patch('app.editor_availability_runtime.measure_saved_files', return_value='c'*64) as measure:
            self.assertEqual(assets.inspect()['ids']['editor'], editor)
            rows[0]['State']['OOMKilled'] = True
            with self.assertRaises(ProviderUnavailable):
                assets.inspect()
            rows[0]['State']['OOMKilled'] = False
            measure.return_value = 'd'*64
            with self.assertRaises(ProviderUnavailable):
                assets.inspect()
            measure.return_value = 'c'*64
            record['context']['operation_id'] = str(uuid4())
            with self.assertRaises(ProviderUnavailable):
                assets.inspect()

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
