"""実プロセスや実UDSを操作せず、停止要求と受付の競合を再現する。"""
import signal
import socket
import stat
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.provisioner_runtime import PROVISIONING_SERVER_SECONDS, serve_provisioner
from app.submission_server import RPC_HANDLER_DEADLINE, UDSServer


class ProvisionerShutdownTests(unittest.TestCase):
    def setUp(self):
        self.handlers = {}
        self.listener = MagicMock()
        self.conn = MagicMock()
        self.handler = MagicMock()
        self.server = UDSServer('/synthetic/provision.sock', self.handler, 2000, 2000,
                                enabled=True, timeout=PROVISIONING_SERVER_SECONDS,
                                max_timeout=60, monotonic=lambda: 100)
        info = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_dev=1, st_ino=2, st_uid=2004)
        self.enterContext(patch('app.provisioner_runtime.signal.signal',
                                side_effect=self.handlers.__setitem__))
        self.enterContext(patch('app.submission_server.socket_parent'))
        self.enterContext(patch('app.submission_server.sys.platform', 'linux'))
        self.enterContext(patch('app.submission_server.socket.AF_UNIX', 1, create=True))
        self.enterContext(patch('app.submission_server.socket.SO_PEERCRED', 17, create=True))
        self.enterContext(patch('app.submission_server.os.geteuid', create=True, return_value=2004))
        self.enterContext(patch('app.submission_server.os.lstat', return_value=info))
        self.enterContext(patch('app.submission_server.os.path.lexists', return_value=False))
        self.enterContext(patch('app.submission_server.os.chmod'))
        self.unlink = self.enterContext(patch('app.submission_server.os.unlink'))
        self.enterContext(patch('app.submission_server.socket.socket', return_value=self.listener))

    def run_server(self, accept):
        def once():
            self.assertEqual(self.listener.accept.call_count, 1)
            return accept()
        self.listener.accept.side_effect = once
        serve_provisioner(self.server)
        self.listener.close.assert_called_once()
        self.assertIsNone(self.server.listener)
        self.unlink.assert_not_called()

    def test_idle_term_and_int(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=sig):
                self.listener.reset_mock()
                def idle():
                    self.handlers[sig](sig, None)
                    raise socket.timeout()
                self.run_server(idle)
                self.listener.settimeout.assert_called_with(0.5)
                self.listener.accept.assert_called_once()
                self.handler.handle.assert_not_called()

    def test_stop_during_accept_discards_connection(self):
        def accept():
            self.handlers[signal.SIGTERM](signal.SIGTERM, None)
            return self.conn, None
        self.run_server(accept)
        self.conn.__exit__.assert_called_once()
        self.conn.recv.assert_not_called()
        self.handler.handle.assert_not_called()

    def test_admitted_handler_finishes_once_with_original_budget(self):
        self.conn.getsockopt.return_value = struct.pack('3i', 42, 2000, 2000)
        self.conn.recv.side_effect = [b'\0\0\0\1', b'x', b'']
        def handle(frame):
            self.handlers[signal.SIGTERM](signal.SIGTERM, None)
            self.handlers[signal.SIGINT](signal.SIGINT, None)
            self.assertEqual(RPC_HANDLER_DEADLINE.get(), 155)
            return b'done'
        self.handler.handle.side_effect = handle
        self.run_server(lambda: (self.conn, None))
        self.listener.accept.assert_called_once()
        self.handler.handle.assert_called_once()
        self.conn.sendall.assert_called_once_with(b'done')
        self.assertIsNone(RPC_HANDLER_DEADLINE.get())

    def test_other_servers_keep_original_accept_timeout(self):
        self.server.serve(lambda: True)
        self.listener.settimeout.assert_called_once_with(PROVISIONING_SERVER_SECONDS)
