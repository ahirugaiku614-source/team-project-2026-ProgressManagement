import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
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

    def test_unexpected_groups_and_published_ports_are_rejected(self):
        host = {'GroupAdd': None, 'PortBindings': {}, 'PublishAllPorts': False}
        self.assertTrue(self.e._private_network_permissions(host))
        for field, value in [('GroupAdd', ['988']), ('PortBindings', {'8080/tcp': [{}]}),
                             ('PublishAllPorts', True)]:
            with self.subTest(field=field):
                self.assertFalse(self.e._private_network_permissions({**host, field: value}))
