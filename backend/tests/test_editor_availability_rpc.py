import secrets
import unittest
from types import SimpleNamespace
from uuid import uuid4

from app.provisioner_rpc import (
    PersonalCredential,
    ProvisionerAuthorizationVerifier,
    ProvisionerRPCServer,
    RemoteProvisionerDriver,
)
from app.submission_provider import ProviderUnavailable
from app.submission_rpc import RPCKeys


class EditorAvailabilityRPCTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.authorization = secrets.token_bytes(32)
        keys = RPCKeys(secrets.token_bytes(32), secrets.token_bytes(32))
        self.deployment = str(uuid4())
        self.operation_id = str(uuid4())
        self.pins = {"container_id": "a" * 64, "files": "b" * 64}
        self.spec = SimpleNamespace(workspace_id=str(uuid4()), basis_id=str(uuid4()),
                                    member_id=1, team_id=2, project_id=3, task_id=4, source_generation=5,
                                    credential=PersonalCredential(self.deployment, 1))
        executor = SimpleNamespace(change_editor_availability=self.execute)
        self.server = ProvisionerRPCServer(keys, ProvisionerAuthorizationVerifier(self.authorization), executor)
        self.transport = SimpleNamespace(exchange=self.server.handle)
        self.driver = RemoteProvisionerDriver(keys, self.transport, self.authorization)

    def execute(self, req):
        self.requests.append(req)
        return {"AVAILABILITY_STATUS": "MISSING", "AVAILABILITY_SUSPEND": "SUSPENDED",
                "AVAILABILITY_RESUME": "RESUMED"}[req["operation"]]

    def test_signed_availability_routes_bind_original_request_and_exact_pins(self):
        for action, state in (("status", "MISSING"), ("suspend", "SUSPENDED"), ("resume", "RESUMED")):
            self.assertEqual(self.driver.editor_availability(
                self.spec, self.deployment, self.operation_id, action, **self.pins), state)
            request = self.requests[-1]
            self.assertEqual(request["request_id"], self.deployment)
            self.assertEqual(request["availability"], {**self.pins, "operation_id": self.operation_id})
            self.assertEqual(request["editor_password"], self.spec.credential.metadata())

    def test_wrong_signature_cannot_invoke_runtime(self):
        self.driver.issuer.key = secrets.token_bytes(32)
        with self.assertRaises(ProviderUnavailable):
            self.driver.editor_availability(self.spec, self.deployment, self.operation_id, "suspend", **self.pins)
        self.assertEqual(self.requests, [])

    def test_signed_status_carries_the_pre_stop_marker(self):
        self.server.executor.change_editor_availability = lambda request: 'DRAINING'
        self.assertEqual(self.driver.editor_availability(
            self.spec, self.deployment, self.operation_id, 'status', **self.pins), 'DRAINING')

    def test_wrong_original_request_cannot_invoke_runtime(self):
        with self.assertRaises(ProviderUnavailable):
            self.driver.editor_availability(self.spec, str(uuid4()), self.operation_id, "resume", **self.pins)
        self.assertEqual(self.requests, [])
