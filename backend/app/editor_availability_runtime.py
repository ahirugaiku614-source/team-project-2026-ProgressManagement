"""Preserve the deployed Editor while suspending or resuming its runtime."""

import json
import os
import re
import time
from uuid import UUID

from app.editor_password_network import PasswordNetwork
from app.ready_password_runtime import FILES, save_record
from app.submission_ledger import private_parent
from app.submission_provider import ProviderUnavailable
from app.workspace_bootstrap import private_bytes


def require(condition):
    if not condition:
        raise ProviderUnavailable("Editor availability verification failed")


def require_open(runtime, req):
    workspace = str(UUID(req["workspace_id"]))
    path = runtime.routes_file.parent / "editor-availability" / (workspace + ".json")
    if os.path.lexists(path):
        entry = json.loads(private_bytes(str(path), 8192))
        require(entry["state"] == "RESUMED")


def await_quiescent(probe, timeout):
    deadline = time.monotonic() + timeout
    while not probe():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.1, remaining))
    return True


def clean_exit(state):
    return (state['Status'] == 'exited' and state['Running'] is False
            and state['ExitCode'] == 0 and state['OOMKilled'] is False and state['Error'] == '')


def measure_saved_files(runtime, req):
    uid = runtime._member_uid(req["member_id"])
    workspace = str(UUID(req["workspace_id"]))
    _, host_root = runtime._member_workspaces_roots(req["member_id"])
    image = runtime.settings.get("editor_availability_probe_image", "")
    require(re.fullmatch("sha256:[0-9a-f]{64}", image))
    source = str(host_root / ("w-" + workspace))
    require(source.startswith("/") and not any(c in source for c in "\n\r,"))
    result = runtime._run_docker([
        "run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--pids-limit", "16", "--memory", "64m",
        "--user", f"{uid}:{uid}", "--mount", f"type=bind,src={source},dst=/data,readonly",
        "--entrypoint", "python", image, "-IB", "-c", FILES,
    ])
    return result.stdout.strip()


def from_rpc(runtime, req):
    """Execute an authenticated management request with runtime-side probes."""
    pins = req["availability"]
    container_id = pins["container_id"]

    def connections_closed():
        rows = json.loads(runtime._run_docker(["inspect", container_id]).stdout)
        require(len(rows) == 1 and rows[0]["Id"] == container_id)
        row = rows[0]
        require(not row["HostConfig"]["AutoRemove"]
                and row["HostConfig"]["RestartPolicy"]["Name"] in {"", "no"})
        if row["State"]["Status"] == "exited":
            return True
        require(row["State"]["Status"] == "running")
        for family in ("tcp", "tcp6"):
            proc = runtime._run_docker(["exec", container_id, "/bin/cat", f"/proc/net/{family}"])
            for line in proc.stdout.splitlines()[1:]:
                fields = line.split()
                if fields[1].endswith(":1F90") and fields[3] not in {"06", "07", "0A"}:
                    return False
        return True

    return transition(runtime, req, action=req["operation"].removeprefix("AVAILABILITY_").lower(),
                      request_id=req["request_id"], operation_id=pins["operation_id"],
                      container_id=container_id, files=pins["files"],
                      assert_quiescent=lambda: await_quiescent(connections_closed, runtime._remaining(3)),
                      measure_files=lambda: measure_saved_files(runtime, req))


def transition(runtime, req, *, action, operation_id, container_id, files, request_id=None,
               assert_quiescent, measure_files):
    """Run behind a management gate that denies leases while the Editor is stopped.

    The caller supplies a live gate check and an independent read-only file
    manifest measurement. Both must remain available when the Editor is stopped.
    The same operation ID identifies suspension and the corresponding resume.
    """
    import fcntl

    require(action in {"suspend", "resume", "status"})
    workspace = str(UUID(req["workspace_id"]))
    operation_id = str(UUID(operation_id))
    require(re.fullmatch("[0-9a-f]{64}", container_id) and re.fullmatch("[0-9a-f]{64}", files))
    require(runtime.settings.get("editor_availability_targets", {}).get(workspace) == container_id)
    parent = runtime.routes_file.parent / "editor-availability"
    parent.mkdir(mode=0o700, exist_ok=True)
    path = parent / (workspace + ".json")
    private_parent(path)
    descriptor = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ProviderUnavailable("Another Editor availability operation is active") from exc
        runtime._guard_cleanup(req)
        context = {"operation_id": operation_id, "container_id": container_id,
                   "binding": runtime._binding(req), "request_id": request_id,
                   "credential": req.get("editor_password"), "files": files}
        record = json.loads(private_bytes(str(path), 8192)) if os.path.lexists(path) else None
        retired_operation = parent / f"{workspace}-{operation_id}.json"
        require(not os.path.lexists(retired_operation))
        if action == "status" and (not record or record["context"]["operation_id"] != operation_id):
            return "MISSING"
        previous_record = None
        if record and record["context"]["operation_id"] != operation_id:
            require(action == "suspend" and record["state"] == "RESUMED")
            previous_record = record
            record = None
        require(record is None or record["context"] == context)
        require(record is not None or action == "suspend")

        if record is None:
            if previous_record:
                previous = previous_record["context"]["operation_id"]
                require(previous == str(UUID(previous)))
                save_record(parent / f"{workspace}-{previous}.json", previous_record)
            # This record certifies that this operation has not issued a stop signal.
            record = {"context": context, "state": "DRAINING"}
            save_record(path, record)
        draining = record["state"] == "DRAINING"
        if draining and action == "status":
            return "DRAINING"
        require(not draining or action == "suspend")

        def editor_state():
            rows = json.loads(runtime._run_docker(["inspect", container_id]).stdout)
            require(len(rows) == 1 and rows[0]["Id"] == container_id)
            state = rows[0]["State"]["Status"]
            require(state in {"running", "exited"})
            if state == "exited":
                require(clean_exit(rows[0]["State"]))
            return state

        state = editor_state()
        if action == "status" and (
            (record["state"] == "STOP_REQUESTED" and state == "running")
            or (record["state"] == "START_REQUESTED" and state == "exited")
        ):
            return record["state"]
        require(assert_quiescent())
        stopped = container_id if state == "exited" else None
        ids = runtime._check_recovery_containers(req, stopped_editor_id=stopped)
        require(ids[0] == container_id)
        if stopped and "editor_password" in req:
            require(PasswordNetwork(runtime).topology(req, stopped_editor_id=stopped)[0] == container_id)
        if not draining:
            require(record["collector_id"] == ids[1])
        require(measure_files() == files and editor_state() == state)
        if draining:
            require(state == "running" and runtime.lookup(req) is not None)
            record.update(collector_id=ids[1], state="STOP_REQUESTED")
            save_record(path, record)
            require(assert_quiescent())
            # Send TERM without Docker stop's automatic SIGKILL escalation.
            runtime._run_docker(["kill", "--signal", "TERM", container_id])

        if action == "status":
            if record["state"] in {"STOP_REQUESTED", "SUSPENDED"} and state == "exited":
                record["state"] = "SUSPENDED"
                save_record(path, record)
            elif (record["state"] in {"START_REQUESTED", "RESUMED"} and state == "running"
                  and runtime.lookup(req) is not None):
                require(measure_files() == files and editor_state() == "running")
                record["state"] = "RESUMED"
                save_record(path, record)
            else:
                require(record["state"] in {"STOP_REQUESTED", "START_REQUESTED"})
            return record["state"]

        if action == "suspend":
            require(record["state"] in {"STOP_REQUESTED", "SUSPENDED"})
            if record["state"] == "STOP_REQUESTED":
                while editor_state() != "exited":
                    time.sleep(min(0.1, runtime._remaining(0.1)))
                require(runtime._check_recovery_containers(req, stopped_editor_id=container_id) == ids)
                require(measure_files() == files and editor_state() == "exited")
                record["state"] = "SUSPENDED"
                save_record(path, record)
            require(editor_state() == "exited")
        else:
            require(record["state"] in {"SUSPENDED", "START_REQUESTED", "RESUMED"})
            if record["state"] == "SUSPENDED":
                require(state == "exited")
                record["state"] = "START_REQUESTED"
                save_record(path, record)
                require(assert_quiescent())
                runtime._run_docker(["start", container_id])
            # With START_REQUESTED already on disk, do not replay an unconfirmed
            # start. Confirm the original container and its signed readiness.
            require(editor_state() == "running")
            require(runtime._check_recovery_containers(req) == ids)
            require(runtime.lookup(req) is not None)
            require(measure_files() == files and editor_state() == "running")
            record["state"] = "RESUMED"
            save_record(path, record)
        return record["state"]
