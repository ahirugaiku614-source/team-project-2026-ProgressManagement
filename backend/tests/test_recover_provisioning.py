import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from app.provisioner_runtime import DockerRuntimeExecutor
from app.submission_provider import ProviderUnavailable


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.req = {'workspace_id': str(uuid4()), 'request_id': str(uuid4()), 'operation': 'RECOVER'}
        self.e = object.__new__(DockerRuntimeExecutor)
        self.e.prefix = 'fixture'
        self.e.backend_collector_sockets_root = '/run/collector'
        self.e.routes_file = Path(self.tmp.name) / 'routes.json'
        ws = self.req['workspace_id']
        self.e.routes_file.write_text(json.dumps({ws: f'ws://auto-ed-{ws[:8]}:8080'}))
        self.steps = Mock()
        for method in ('require_readiness_configuration', '_check_recovery_containers',
                       '_await_readiness', '_confirm_gateway', '_publish_receipt'):
            setattr(self.e, method, getattr(self.steps, method))

    def test_completion_requires_verified_activation_and_final_readiness(self):
        self.e.recover(self.req)
        self.assertEqual([call[0] for call in self.steps.mock_calls], [
            'require_readiness_configuration', '_check_recovery_containers', '_await_readiness',
            '_confirm_gateway', '_check_recovery_containers', '_await_readiness', '_publish_receipt'])

    def test_failures_do_not_publish_receipts(self):
        for name, effects in [('_check_recovery_containers', [ValueError()]),
                              ('_await_readiness', [None, ValueError()]),
                              ('_confirm_gateway', [ValueError()])]:
            with self.subTest(name=name):
                method = getattr(self.e, name)
                method.side_effect = effects
                with self.assertRaises(ValueError):
                    self.e.recover(self.req)
                method.side_effect = None
                self.e._publish_receipt.assert_not_called()

    def test_existing_conflicting_receipt_and_missing_route_are_preserved(self):
        self.e.routes_file.write_text('{}')
        with self.assertRaises(ProviderUnavailable):
            self.e.recover(self.req)
        proof = self.e.routes_file.parent / 'provisioning-receipts'
        proof.mkdir()
        receipt = proof / (self.req['workspace_id'] + '.json')
        receipt.write_text('{}')
        self.e.lookup = Mock(return_value=None)
        with self.assertRaises(ProviderUnavailable):
            self.e.recover(self.req)
        self.assertEqual(receipt.read_text(), '{}')
        self.e._publish_receipt.assert_not_called()
        self.e._confirm_gateway.assert_not_called()

    def test_personal_recovery_checks_live_credential_and_identity_before_receipt(self):
        for failure in (None, 'config', 'cookie', 'id', 'isolation'):
            with self.subTest(failure=failure):
                self.e.routes_file.write_text('{}')
                self.e._publish_receipt.reset_mock()
                ws = self.req['workspace_id']
                ids = ('1'*64, '2'*64)
                self.e._check_recovery_containers.return_value = ids
                self.e.host_runtime_root = Path(self.tmp.name)
                self.e._member_uid = Mock(return_value=2001)
                self.e._write_routes_and_reload = Mock(side_effect=lambda updates, **kw:
                    self.e.routes_file.write_text(json.dumps(updates)))
                phc = '$argon2id$v=19$m=32768,t=3,p=1$' + 'a'*22 + '$' + 'b'*43
                req = dict(self.req, member_id=1, editor_password={
                    'request_id': self.req['request_id'], 'version': 1, 'phc': phc})
                def probe(args, **kwargs):
                    self.assertNotIn(phc, args)
                    config = '/data/config.yaml' in args[-1]
                    return Mock(returncode=int(failure == 'config' and config),
                                stdout='[false, false]' if failure == 'cookie' else '[true, true]')
                self.e._run_command = Mock(side_effect=probe)
                with patch('app.provisioner_runtime.PasswordNetwork') as cls:
                    network = cls.return_value
                    network.pins.return_value = {'probe_image': 'fixture', 'gateway': 'gateway'}
                    topology = ('3'*64 if failure == 'id' else ids[0], 'net', '172.20.0.3')
                    network.measure.return_value = topology
                    network.topology.return_value = () if failure == 'isolation' else topology
                    if failure:
                        with self.assertRaises(ProviderUnavailable):
                            self.e.recover(req)
                        self.e._publish_receipt.assert_not_called()
                        self.e._write_routes_and_reload.assert_not_called()
                    else:
                        self.e.recover(req)
                        self.e._publish_receipt.assert_called_once()
                        self.assertIn(ws, json.loads(self.e.routes_file.read_text()))
                        proof = self.e.routes_file.parent / 'provisioning-receipts'
                        proof.mkdir()
                        (proof / (ws + '.json')).write_text('{}')
                        self.e.lookup = Mock(return_value=self.e._publish_receipt.call_args.args[1])
                        self.e.recover(req)
                        self.e._publish_receipt.assert_called_once()
                        self.e._write_routes_and_reload.assert_called_once()
                        (proof / (ws + '.json')).unlink()

    def test_unexpected_groups_and_published_ports_are_rejected(self):
        host = {'GroupAdd': None, 'PortBindings': {}, 'PublishAllPorts': False}
        self.assertTrue(self.e._private_network_permissions(host))
        for field, value in [('GroupAdd', ['988']), ('PortBindings', {'8080/tcp': [{}]}),
                             ('PublishAllPorts', True)]:
            with self.subTest(field=field):
                self.assertFalse(self.e._private_network_permissions({**host, field: value}))
