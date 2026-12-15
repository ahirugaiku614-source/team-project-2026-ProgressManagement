import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.editor_availability_runtime import await_quiescent, from_rpc, require_open, transition
from app.submission_provider import ProviderUnavailable

pytest.importorskip("fcntl")

EDITOR = "a" * 64
COLLECTOR = "b" * 64
FILES = "c" * 64


class Runtime:
    def __init__(self, root, workspace):
        self.routes_file = root / "routes.json"
        self.settings = {"editor_availability_targets": {workspace: EDITOR}}
        self.state = "running"
        self.mutations = []
        self.lost_response = False
        self.ready = True

    def _guard_cleanup(self, req):
        pass

    def _binding(self, req):
        return req["workspace_id"]

    def _check_recovery_containers(self, req, stopped_editor_id=None):
        assert stopped_editor_id == (EDITOR if self.state == "exited" else None)
        return EDITOR, COLLECTOR

    def lookup(self, req):
        return self.ready

    def _run_docker(self, args):
        if args == ["inspect", EDITOR]:
            state = dict(Status=self.state, Running=self.state == 'running', Error='',
                         OOMKilled=False, ExitCode=getattr(self, 'exit_code', 0))
            return SimpleNamespace(stdout=json.dumps([{"Id": EDITOR, "State": state}]))
        self.mutations.append(args)
        if args == ["kill", "--signal", "TERM", EDITOR]:
            self.state = "exited"
        elif args == ["start", EDITOR]:
            self.state = "running"
        else:
            pytest.fail("Unexpected runtime mutation")
        if self.lost_response:
            raise ProviderUnavailable("Simulated response loss after mutation")


@pytest.fixture
def availability(tmp_path, monkeypatch):
    # pytest's system tmp directory has a writable ancestor on standard Linux.
    # Runtime calls still use the actual owner-only checks in production.
    monkeypatch.setattr("app.editor_availability_runtime.private_parent", lambda path: None)
    monkeypatch.setattr(
        "app.editor_availability_runtime.private_bytes", lambda path, limit: open(path, "rb").read(limit)
    )
    workspace = str(uuid4())
    req = {"workspace_id": workspace}
    runtime = Runtime(tmp_path, workspace)
    operation = dict(operation_id=str(uuid4()), container_id=EDITOR, files=FILES,
                     assert_quiescent=lambda: True, measure_files=lambda: FILES)

    def change(action, **overrides):
        return transition(runtime, req, action=action, **(operation | overrides))

    return runtime, change


def test_suspend_and_resume_only_mutate_same_editor(availability):
    runtime, change = availability
    assert change("suspend") == "SUSPENDED"
    assert change("suspend") == "SUSPENDED"
    assert change("resume") == "RESUMED"
    assert change("resume") == "RESUMED"
    assert runtime.mutations == [["kill", "--signal", "TERM", EDITOR], ["start", EDITOR]]


def test_abnormal_exit_does_not_confirm_suspension(availability):
    runtime, change = availability
    runtime.exit_code = 137
    for action in ('suspend', 'status'):
        with pytest.raises(ProviderUnavailable):
            change(action)
    assert len(runtime.mutations) == 1


def test_requires_gate_identity_and_file_match(availability):
    runtime, change = availability
    for overrides in ({"assert_quiescent": lambda: False}, {"container_id": "d" * 64},
                      {"measure_files": lambda: "e" * 64}):
        with pytest.raises(ProviderUnavailable):
            change("suspend", **overrides)
    assert runtime.mutations == []


def test_waits_only_until_editor_connections_drain(monkeypatch):
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr('app.editor_availability_runtime.time.monotonic', lambda: now)
    monkeypatch.setattr('app.editor_availability_runtime.time.sleep', sleep)
    assert await_quiescent(lambda: now >= 0.2, 0.5)
    assert now == pytest.approx(0.2)
    assert not await_quiescent(lambda: False, 0.3)
    assert now == pytest.approx(0.5)


def test_drain_timeout_is_durable_and_explicit_retry_can_stop_once(availability):
    runtime, change = availability
    with pytest.raises(ProviderUnavailable):
        change('suspend', assert_quiescent=lambda: False)
    assert change('status') == 'DRAINING'
    with pytest.raises(ProviderUnavailable):
        change('resume')
    assert runtime.state == 'running'
    assert runtime.mutations == []
    assert change('suspend') == 'SUSPENDED'
    assert change('suspend') == 'SUSPENDED'
    assert runtime.mutations == [['kill', '--signal', 'TERM', EDITOR]]


@pytest.mark.parametrize('active_family', ['tcp', 'tcp6'])
def test_rpc_checks_both_families_and_records_before_signal(tmp_path, monkeypatch, active_family):
    workspace = str(uuid4())
    runtime = Runtime(tmp_path, workspace)
    runtime.settings['editor_availability_probe_image'] = 'sha256:' + 'd' * 64
    record = tmp_path / 'editor-availability' / f'{workspace}.json'
    seen = set()
    now = 0.0
    active = True

    def sleep(seconds):
        nonlocal now
        now += seconds

    def docker(args):
        if args == ['inspect', EDITOR]:
            return SimpleNamespace(stdout=json.dumps([{
                'Id': EDITOR, 'State': dict(Status=runtime.state, Running=runtime.state == 'running',
                                           Error='', ExitCode=0, OOMKilled=False),
                'HostConfig': {'AutoRemove': False, 'RestartPolicy': {'Name': 'no'}},
            }]))
        if args[:3] == ['exec', EDITOR, '/bin/cat']:
            family = args[3].rsplit('/', 1)[-1]
            seen.add(family)
            assert json.loads(record.read_text())['state'] in {'DRAINING', 'STOP_REQUESTED'}
            state = '01' if active and family == active_family else '06'
            return SimpleNamespace(stdout=f'header\n0: 00000000:1F90 00000000:0000 {state}\n')
        if args[0] == 'run':
            assert args[args.index('--mount') + 1].endswith(',readonly')
            return SimpleNamespace(stdout=FILES + '\n')
        assert json.loads(record.read_text())['state'] == 'STOP_REQUESTED'
        return Runtime._run_docker(runtime, args)

    monkeypatch.setattr('app.editor_availability_runtime.private_parent', lambda path: None)
    monkeypatch.setattr('app.editor_availability_runtime.private_bytes', lambda path, limit: Path(path).read_bytes())
    monkeypatch.setattr('app.editor_availability_runtime.time.monotonic', lambda: now)
    monkeypatch.setattr('app.editor_availability_runtime.time.sleep', sleep)
    runtime._member_uid = lambda member_id: 2001
    runtime._member_workspaces_roots = lambda member_id: (tmp_path, tmp_path)
    runtime._remaining = lambda limit: limit
    runtime._run_docker = docker
    req = {'workspace_id': workspace, 'member_id': 1, 'request_id': str(uuid4()),
           'operation': 'AVAILABILITY_SUSPEND', 'availability': {
               'container_id': EDITOR, 'operation_id': str(uuid4()), 'files': FILES,
           }}
    with pytest.raises(ProviderUnavailable):
        from_rpc(runtime, req)
    assert active_family in seen
    assert now == pytest.approx(3)
    assert runtime.mutations == []
    assert from_rpc(runtime, req | {'operation': 'AVAILABILITY_STATUS'}) == 'DRAINING'
    active = False
    seen.clear()
    assert from_rpc(runtime, req) == 'SUSPENDED'
    assert seen == {'tcp', 'tcp6'}
    assert runtime.mutations == [['kill', '--signal', 'TERM', EDITOR]]


def test_lost_responses_reconcile_without_signalling_or_starting_twice(availability):
    runtime, change = availability
    runtime.lost_response = True
    assert change("status") == "MISSING"
    with pytest.raises(ProviderUnavailable):
        change("suspend")
    assert change("status") == "SUSPENDED"
    with pytest.raises(ProviderUnavailable):
        change("resume")
    assert change("status") == "RESUMED"
    assert len(runtime.mutations) == 2


def test_resume_requires_original_operation_and_verified_readiness(availability):
    runtime, change = availability
    assert change("suspend") == "SUSPENDED"
    with pytest.raises(ProviderUnavailable):
        change("resume", operation_id=str(uuid4()))
    runtime.ready = None
    with pytest.raises(ProviderUnavailable):
        change("resume")
    runtime.ready = True
    assert change("resume") == "RESUMED"
    assert len(runtime.mutations) == 2


def test_new_cycle_is_allowed_and_archived_operation_cannot_signal_again(availability):
    runtime, change = availability
    assert change("suspend") == "SUSPENDED"
    assert change("resume") == "RESUMED"
    next_operation = str(uuid4())
    assert change("suspend", operation_id=next_operation) == "SUSPENDED"
    with pytest.raises(ProviderUnavailable):
        change("resume")
    assert change("resume", operation_id=next_operation) == "RESUMED"
    assert len(runtime.mutations) == 4


def test_runtime_mutation_gate_blocks_provision_or_retire_until_resume(availability):
    runtime, change = availability
    request = {"workspace_id": next(iter(runtime.settings["editor_availability_targets"]))}
    require_open(runtime, request)
    assert change("suspend") == "SUSPENDED"
    with pytest.raises(ProviderUnavailable):
        require_open(runtime, request)
    assert change("resume") == "RESUMED"
    require_open(runtime, request)


def test_status_does_not_confirm_terminal_state_when_editor_changes_during_measurement(availability):
    runtime, change = availability
    runtime.lost_response = True
    with pytest.raises(ProviderUnavailable):
        change("suspend")

    def changes_while_measuring():
        runtime.state = "running"
        return FILES

    with pytest.raises(ProviderUnavailable):
        change("status", measure_files=changes_while_measuring)
    assert change("status") == "STOP_REQUESTED"
    assert len(runtime.mutations) == 1


def test_suspend_does_not_confirm_when_editor_restarts_during_final_measurement(availability):
    runtime, change = availability

    def restarts_while_measuring():
        if runtime.state == "exited":
            runtime.state = "running"
        return FILES

    with pytest.raises(ProviderUnavailable):
        change("suspend", measure_files=restarts_while_measuring)
    assert change("status") == "STOP_REQUESTED"
    assert runtime.mutations == [["kill", "--signal", "TERM", EDITOR]]


def test_resume_does_not_confirm_when_editor_exits_during_final_measurement(availability):
    runtime, change = availability
    assert change("suspend") == "SUSPENDED"

    def exits_while_measuring():
        if runtime.state == "running":
            runtime.state = "exited"
        return FILES

    with pytest.raises(ProviderUnavailable):
        change("resume", measure_files=exits_while_measuring)
    assert change("status") == "START_REQUESTED"
    with pytest.raises(ProviderUnavailable):
        change("resume")
    assert runtime.mutations == [["kill", "--signal", "TERM", EDITOR], ["start", EDITOR]]
