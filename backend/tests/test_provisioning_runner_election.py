import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


def run_child(directory, name):
    os.environ['DATABASE_URL'] = 'sqlite://'
    from app.provisioning_runner import ProvisioningRunner

    tempfile.tempdir = directory
    root = Path(directory)

    def disconnected():
        (root / (name + '.active')).touch()
        if name == 'draining':
            while not (root / 'release').exists():
                time.sleep(0.05)
        raise ConnectionError('synthetic database disconnect')

    runner = ProvisioningRunner(object(), disconnected)
    runner.start()
    (root / (name + '.started')).touch()
    sys.stdin.readline()
    runner.close()
    if name == 'draining':
        (root / 'close-returned').touch()
        runner.thread.join()


class ElectionTests(unittest.TestCase):
    def wait_for(self, path, proc):
        deadline = time.monotonic() + 10
        while not path.exists():
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def handover(self, crash, drain=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            children = []
            try:
                owner = 'draining' if drain else 'first'
                for name in (owner, 'second'):
                    proc = subprocess.Popen(
                        [sys.executable, __file__, directory, name], stdin=subprocess.PIPE,
                        env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1])})
                    children.append(proc)
                    self.wait_for(root / (name + '.started'), proc)
                    if name == owner:
                        self.wait_for(root / (owner + '.active'), proc)
                        if drain:
                            # Replace the old temp-file pathname before the contender starts.
                            path = root / 'team-provisioning-runner.lock'
                            path.touch()
                            path.unlink()
                            path.touch()
                            proc.stdin.write(b'quit\n')
                            proc.stdin.flush()
                            self.wait_for(root / 'close-returned', proc)
                time.sleep(1.4)  # let the standby retry after the owner's DB error
                self.assertFalse((root / 'second.active').exists())
                first, second = children
                if crash:
                    first.kill()
                elif drain:
                    (root / 'release').touch()
                else:
                    first.stdin.write(b'quit\n')
                    first.stdin.flush()
                first.wait(timeout=10)
                if not crash:
                    self.assertEqual(first.returncode, 0)
                self.wait_for(root / 'second.active', second)
            finally:
                (root / 'release').touch()
                for proc in children:
                    proc.stdin.close()
                    if proc.poll() is None:
                        proc.wait(timeout=10)

    def test_graceful_handover(self):
        self.handover(False)

    def test_crash_handover(self):
        self.handover(True)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux directory flock')
    def test_lock_file_replacement_during_drain(self):
        self.handover(False, drain=True)


if __name__ == '__main__':
    run_child(*sys.argv[1:])
