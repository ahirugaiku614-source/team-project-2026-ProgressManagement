"""管理側の処理待機設定だけを検証し、認可期限と既存上限は維持する。"""
import os
import unittest
from unittest.mock import patch

import test_projects  # 実DBを参照しない既存の合成SQLite fixtureを利用する。
from app.managed_process import ManagedProcess
from app.submission_provider import ProviderUnavailable
from app.submission_rpc import CollectorRPCClient, RPCKeys
from app.submission_server import UDSServer

ENVIRONMENTS = ('COLLECTION_WORKER_TIMEOUT_SECONDS', 'COLLECTION_SERVER_TIMEOUT_SECONDS',
                'COLLECTION_RPC_TIMEOUT_SECONDS')


def factories():
    return (lambda **kw: ManagedProcess(**kw),
            lambda **kw: UDSServer('/run/unused-timeout-test.sock', object(), 2000, 2000, **kw),
            lambda **kw: CollectorRPCClient(RPCKeys(b'a' * 32, b'b' * 32), object(), lambda _: 1, **kw))


class CollectionTimeoutTests(unittest.TestCase):
    def test_unconfigured_defaults_are_unchanged(self):
        env = {k: v for k, v in os.environ.items() if k not in ENVIRONMENTS}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual([make().timeout for make in factories()], [3, 5, 5])

    def test_measured_worker_budget_has_larger_outer_budgets(self):
        with patch.dict(os.environ, dict(zip(ENVIRONMENTS, ('6', '9', '10')))):
            worker, server, rpc = [make().timeout for make in factories()]
            self.assertEqual((worker, server, rpc), (6, 9, 10))
            self.assertTrue(worker < server < rpc < 15)

    def test_explicit_budget_ignores_environment(self):
        for name, make in zip(ENVIRONMENTS, factories()):
            with self.subTest(name=name), patch.dict(os.environ, {name: 'invalid'}):
                self.assertEqual(make(timeout=1).timeout, 1)

    def test_explicit_none_is_still_rejected(self):
        for make in factories():
            with self.subTest(factory=make), self.assertRaises((ValueError, ProviderUnavailable)):
                make(timeout=None)

    def test_invalid_or_unbounded_environment_is_rejected(self):
        for name, make in zip(ENVIRONMENTS, factories()):
            for value in ('0', '-1', 'nan', 'inf', 'invalid', '61'):
                with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                    with self.assertRaises((ValueError, ProviderUnavailable)):
                        make()

    def test_worker_existing_maximum_eight_is_unchanged(self):
        with patch.dict(os.environ, {ENVIRONMENTS[0]: '9'}), self.assertRaises(ValueError):
            ManagedProcess()


if __name__ == '__main__':
    unittest.main()
