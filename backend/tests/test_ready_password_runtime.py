"""署名RPCの境界と、隔離runtimeの状態機械。Dockerや実Cookieは使用しない。"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from app import ready_password_runtime as target
from app.provisioner_rpc import validate_rollout
from app.submission_provider import ProviderUnavailable


class RuntimeTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.pin="a"*64
        wid=str(uuid4())
        self.old="$argon2id$v=19$m=32768,t=3,p=1$"+"A"*22+"$"+"B"*43
        self.new=self.old.replace("B"*43,"C"*43)
        self.req={"workspace_id":wid,"member_id":1,"operation":"PASSWORD_APPLY",
                  "editor_password":{"request_id":str(uuid4()),"version":1},
                  "rollout":{"operation_id":str(uuid4()),"container_id":self.pin,
                             "target_version":2,"files":"f"*64,"binding":"d"*64,"phc":self.new}}
        self.runtime=Mock()
        self.runtime._lookup_runtime.side_effect = self.runtime.lookup
        self.runtime.routes_file=self.root/"routes.json"
        self.runtime.settings={"ready_password_rollout_targets":{wid:self.pin}}
        self.runtime._member_workspaces_roots.return_value=(self.root,self.root)
        self.runtime.host_runtime_root=self.root
        self.runtime._binding.return_value="b"*64
        self.runtime._request_alias.return_value="test-editor"
        self.runtime._member_uid.return_value=2001
        self.runtime._remaining.return_value=.01
        self.network=Mock()
        self.started="original"
        self.running=True
        self.live=self.on_disk=self.old
        self.network.measure.side_effect=lambda *a,**kw:self.topology()
        self.network.topology.side_effect=lambda *a,**kw:self.topology()
        self.network.pins.return_value=dict(probe_image="probe",session_gateway="sg",gateway="nginx")
        self.runtime._run_command.side_effect=self.probe
        self.runtime._run_docker.side_effect=self.docker
        for ctx in [patch.object(target,"PasswordNetwork",return_value=self.network),
                    patch.object(target,"private_bytes",side_effect=lambda p,_:Path(p).read_bytes()),
                    patch.object(target,"save_record",side_effect=lambda p,d:p.write_text(json.dumps(d))),
                    patch.dict(sys.modules,fcntl=Mock(LOCK_EX=2,LOCK_NB=4))]:
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_final_lookup_keeps_outer_deadline_and_does_not_reuse_external_rpc_age(self):
        from app.provisioner_runtime import DockerRuntimeExecutor, _deadline
        runtime = object.__new__(DockerRuntimeExecutor)
        runtime._monotonic = lambda: 30
        runtime._wall_clock = lambda: 130
        req = {**self.req, "issued_at": 100}
        runtime.collector_image = None
        with self.assertRaises(ProviderUnavailable):
            runtime.lookup(req)
        token = _deadline.set(40)
        try:
            self.assertIsNone(runtime._lookup_runtime(req))
            runtime._monotonic = lambda: 41
            with self.assertRaises(ProviderUnavailable):
                runtime._lookup_runtime(req)
        finally:
            _deadline.reset(token)

    def topology(self):
        return self.pin,"network","172.22.0.5",self.started,0

    def probe(self,cmd,*,input,**kwargs):
        self.assertEqual(cmd[cmd.index("--log-driver")+1],"none")
        self.assertNotIn(self.new," ".join(cmd))
        self.assertNotIn(self.old," ".join(cmd))
        script=cmd[cmd.index("-c")+1]
        if script==target.FILES:
            out="f"*64
        elif script==target.CONNECTIONS:
            out="0"
        elif script==target.CONFIG and cmd[-1]=="read":
            out=self.on_disk
        elif script==target.CONFIG:
            old,new=json.loads(input)
            self.assertEqual((old,new),(self.old,self.new))
            self.on_disk=new
            out=""
        elif script==target.COOKIE:
            out=json.dumps([self.live==self.old,self.live==self.new])
        else:
            self.fail("unexpected helper")
        return SimpleNamespace(returncode=0,stdout=out)

    def docker(self,cmd):
        if cmd==["kill","--signal=TERM",self.pin]:
            self.running=False
        elif cmd==["start",self.pin]:
            self.running=True
            self.live=self.on_disk
            self.started="next"
        elif cmd==["inspect",self.pin]:
            return SimpleNamespace(stdout=json.dumps([{"Id":self.pin,"State":{
                "Status":"running" if self.running else "exited","StartedAt":self.started},
                "Config":{"Labels":{"team.provisioning.binding":"b"*64}}}]))
        else:
            self.fail("unexpected runtime mutation")

    def test_apply_and_retry_same_id_reuse_running_editor(self):
        self.assertEqual(target.handle(self.runtime,self.req)["state"],"VERIFIED")
        self.assertEqual(target.handle(self.runtime,self.req)["state"],"VERIFIED")
        self.assertEqual(self.runtime._run_docker.call_args_list.count(
            ((["start",self.pin],),{})),1)
        self.assertNotIn(self.old,next(self.root.rglob("*.json")).read_text())
        self.assertNotIn(self.new,next(self.root.rglob("*.json")).read_text())

    def test_interrupted_stop_resumes_only_pinned_container(self):
        def interrupt(cmd):
            if cmd==["kill","--signal=TERM",self.pin]:
                self.docker(cmd)
                raise TimeoutError()
            return self.docker(cmd)
        self.runtime._run_docker.side_effect=interrupt
        with self.assertRaises(TimeoutError):
            target.handle(self.runtime,self.req)
        status={**self.req,"operation":"PASSWORD_STATUS","rollout":{
            k:v for k,v in self.req["rollout"].items() if k!="phc"}}
        self.assertEqual(target.handle(self.runtime,status)["state"],"RESTART_REQUESTED")
        self.runtime._run_docker.side_effect=self.docker
        self.on_disk = self.old
        with self.assertRaises(ProviderUnavailable):
            target.handle(self.runtime, self.req)
        self.assertFalse(self.running)
        self.on_disk = self.new
        self.assertEqual(target.handle(self.runtime,self.req)["state"],"VERIFIED")

    def test_reject_wrong_identity_and_file_evidence(self):
        self.req["rollout"]["files"]="1"*64
        with self.assertRaises(ProviderUnavailable):
            target.handle(self.runtime,self.req)
        self.assertEqual(self.old,self.on_disk)
        self.req["rollout"]["container_id"]="2"*64
        with self.assertRaises(ProviderUnavailable):
            target.handle(self.runtime,self.req)

    def test_rpc_rejects_secret_on_status_and_noncanonical_container(self):
        params=self.req["rollout"]
        validate_rollout(params,"PASSWORD_APPLY",self.req["editor_password"])
        with self.assertRaises(Exception):
            validate_rollout(params,"PASSWORD_STATUS",self.req["editor_password"])
        with self.assertRaises(Exception):
            validate_rollout({**params,"container_id":"other"},"PASSWORD_APPLY",self.req["editor_password"])
