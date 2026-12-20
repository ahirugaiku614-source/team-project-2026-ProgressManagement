"""Opt-in, single-flight Collector probe. Only Python imports survive a call."""
import json
import os
import re
import secrets
import select
import subprocess
import threading
import time

from app.submission_provider import ProviderUnavailable


# Recompile once. Each invocation executes the original probe in a fresh namespace,
# with fresh SQLAlchemy Session, DB authorization, private files, nonce and signed UDS.
_LOOP = """
import contextlib, io, json, signal, sys, time
probe = compile(SOURCE, '<collector-ready>', 'exec')
for line in sys.stdin.buffer:
    nonce, payload = json.loads(line)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        previous = sys.stdin
        try:
            sys.stdin = io.StringIO(payload)
            namespace = {'__name__': '__main__'}
            try:
                exec(probe, namespace)
            finally:
                namespace.clear()
        finally:
            sys.stdin = previous
            signal.setitimer(signal.ITIMER_REAL, 0)
    if output.getvalue() != 'READY':
        sys.exit(1)
    print(nonce, flush=True)
    del payload, output, line
"""


def running_pair(rows, names):
    if len(rows) != 2 or len(names) != 2:
        raise ProviderUnavailable('Incomplete readiness pair')
    result = []
    for row, name in zip(rows, names):
        state = row['State']
        if (row['Name'] != '/' + name or not re.fullmatch('[0-9a-f]{64}', row['Id'])
                or state['Running'] is not True or state['Status'] != 'running'
                or not state['StartedAt'] or not state['Pid']):
            raise ProviderUnavailable('Invalid readiness identity')
        result.append((row['Id'], state['StartedAt'], state['Pid'], row['RestartCount']))
    if result[0][0] == result[1][0]:
        raise ProviderUnavailable('Duplicate readiness identity')
    return result


class ProbeProcess:
    def __init__(self, pin):
        cid, started, pid, restarts = pin
        if (not re.fullmatch('[a-f0-9]{64}', cid) or not isinstance(started, str) or not started
                or type(pid) is not int or pid <= 0 or type(restarts) is not int or restarts < 0):
            raise ProviderUnavailable('Collector probe identity invalid')
        self.pin = tuple(pin)
        self.child = None
        self.lock = threading.Lock()

    def close(self):
        with self.lock:
            self._close()

    def _close(self):
        if self.child is None:
            return
        proc = self.child
        proc.stdin.close()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            raise ProviderUnavailable('Collector probe shutdown unconfirmed') from None
        proc.stdout.close()
        self.child = None

    def check(self, rt, script, request):
        if not self.lock.acquire(blocking=False):
            raise ProviderUnavailable('Collector probe busy')
        try:
            return self._check(rt, script, request)
        except Exception:
            if self.child is not None:
                self.child.stdin.close()
            raise ProviderUnavailable('Collector probe unavailable') from None
        finally:
            self.lock.release()

    def _check(self, rt, script, request):
        def identity():
            row, = json.loads(rt._run_docker(['inspect', rt.readiness_client_container]).stdout)
            state = row['State']
            cid = row['Id']
            if (not re.fullmatch('[0-9a-f]{64}', cid) or row['Name'] != '/' + rt.readiness_client_container
                    or state['Running'] is not True or state['Status'] != 'running'
                    or not state['StartedAt'] or not state['Pid']):
                raise ValueError
            return cid, state['StartedAt'], state['Pid'], row['RestartCount']

        before = identity()
        if before != self.pin:
            raise ValueError
        if self.child is not None and self.child.poll() is not None:
            self._close()
        if self.child is None:
            self.child = subprocess.Popen(
                ['docker', 'exec', '-i', before[0], 'python', '-B', '-u', '-c',
                 'SOURCE=' + repr(script) + '\n' + _LOOP, rt.readiness_client_settings],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        proc = self.child
        if self.pin != before or proc.stdin.closed:
            raise ValueError
        nonce = secrets.token_hex(32)
        frame = (json.dumps([nonce, json.dumps(request)]) + '\n').encode()
        if len(frame) > 4096:
            raise ValueError
        end = time.monotonic() + rt._remaining(5)
        if not select.select([], [proc.stdin], [], rt._remaining(1))[1] or proc.stdin.write(frame) != len(frame):
            raise ValueError
        line = b''
        while len(line) < 65:
            if not select.select([proc.stdout], [], [], max(0, end-time.monotonic()))[0]:
                raise ValueError
            chunk = os.read(proc.stdout.fileno(), 65-len(line))
            if not chunk:
                raise ValueError
            line += chunk
        if (line != (nonce+'\n').encode() or identity() != before or proc.poll() is not None
                or time.monotonic() >= end):
            raise ValueError
        rt._remaining()
        return True
