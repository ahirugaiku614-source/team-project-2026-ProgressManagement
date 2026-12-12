"""LOOKUPの用途別HMACと照合先束縛を、実RPC factoryで確認する。"""
import secrets,unittest
import tempfile,json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from app.provisioner_rpc import ProvisionedRuntime,ProvisionerRPCServer,ProvisionerAuthorizationVerifier,RemoteProvisionerDriver
from app.submission_rpc import RPCKeys
from app.submission_provider import ProviderUnavailable

class LookupTests(unittest.TestCase):
    def setUp(self):
        self.keys=RPCKeys(secrets.token_bytes(32),secrets.token_bytes(32));self.authorization=secrets.token_bytes(32)
        self.calls=[]
        class Executor:
            def lookup(inner,request):
                self.calls.append(request['operation'])
                return ProvisionedRuntime('ws://editor-a:8080','/run/collector/collect.sock','editor-a')
            def provision(inner,request):raise AssertionError('LOOKUP must not provision')
        server=ProvisionerRPCServer(self.keys,ProvisionerAuthorizationVerifier(self.authorization),Executor())
        class Transport:
            def exchange(inner,frame):return server.handle(frame)
        self.transport=Transport()
        self.spec=SimpleNamespace(workspace_id=str(uuid4()),basis_id=str(uuid4()),member_id=1,team_id=1,project_id=1,task_id=1,source_generation=1)
    def test_authenticated_lookup_does_not_provision(self):
        driver=RemoteProvisionerDriver(self.keys,self.transport,self.authorization)
        receipt=driver.lookup(self.spec)
        self.assertEqual(receipt.container_name,'editor-a');self.assertEqual(self.calls,['LOOKUP'])
    def test_wrong_authorization_key_never_reads_runtime(self):
        driver=RemoteProvisionerDriver(self.keys,self.transport,secrets.token_bytes(32))
        with self.assertRaises(ProviderUnavailable):driver.lookup(self.spec)
        self.assertEqual(self.calls,[])

class ReceiptTests(unittest.TestCase):
    def test_lookup_requires_full_identity_and_completed_receipt(self):
        from app.provisioner_runtime import DockerRuntimeExecutor
        with tempfile.TemporaryDirectory() as folder:
            executor=object.__new__(DockerRuntimeExecutor)
            executor.routes_file=Path(folder)/'routes.json';executor.prefix='lookup-test'
            executor.editor_image='editor-fixed';executor.collector_image='collector-fixed'
            executor.settings={'default_member_uid':2001};executor.member_uids={}
            executor.backend_collector_sockets_root='/run/collector-auto'
            # この試験は完了証跡と全識別情報を対象にする。実readinessは専用結合試験で検証する。
            executor._await_readiness=lambda *args:None
            request={'workspace_id':str(uuid4()),'basis_id':str(uuid4()),'member_id':1,
                     'team_id':1,'project_id':1,'task_id':1,'source_generation':1}
            ws=request['workspace_id'];names=[executor._container_name(ws),executor._collector_container_name(ws)]
            rows=[{'Name':'/'+name,'State':{'Running':True},'Config':{'Image':image,'User':'2001:2001',
                   'Labels':{'team.provisioning.binding':executor._binding(request)}},'HostConfig':{'ReadonlyRootfs':True}}
                  for name,image in zip(names,('editor-fixed','collector-fixed'))]
            commands=[]
            def inspect(args,**kwargs):
                commands.append(args)
                return SimpleNamespace(returncode=0,stdout=json.dumps(rows))
            executor._run_docker=inspect
            upstream=f'ws://{executor._alias_name(ws)}:8080'
            executor.routes_file.write_text(json.dumps({ws:upstream}))
            self.assertIsNone(executor.lookup(request))
            runtime=ProvisionedRuntime(upstream,f'/run/collector-auto/{ws}/socket/collect.sock',names[0])
            executor._publish_receipt(request,runtime)
            self.assertEqual(executor.lookup(request),runtime)
            executor.settings['editor_image'] = executor.editor_image
            executor.editor_image = 'new-standard-editor'
            self.assertEqual(executor.lookup(request),runtime)
            rows[0]['Config']['Image'] = executor.editor_image
            self.assertIsNone(executor.lookup(request))
            rows[0]['Config']['Image'] = executor.settings['editor_image']
            for field in ('member_id','project_id','task_id','team_id','source_generation'):
                self.assertIsNone(executor.lookup({**request,field:request[field]+1}))
            rows[1]['Config']['Labels']={}
            self.assertIsNone(executor.lookup(request))
            self.assertTrue(all(cmd[0]=='inspect' for cmd in commands))

    def test_completed_receipt_is_exclusive_and_incomplete_route_is_not_a_receipt(self):
        from app.provisioner_runtime import DockerRuntimeExecutor
        with tempfile.TemporaryDirectory() as folder:
            executor=object.__new__(DockerRuntimeExecutor)
            executor.routes_file=Path(folder)/'routes.json'
            executor.editor_image='editor@sha256:'+'1'*64
            executor.collector_image='collector@sha256:'+'2'*64
            request={'workspace_id':str(uuid4()),'basis_id':str(uuid4()),'member_id':1,
                     'team_id':1,'project_id':1,'task_id':1,'source_generation':1}
            receipt=ProvisionedRuntime('ws://editor-a:8080','/run/collector/collect.sock','editor-a')
            proof=Path(folder)/'provisioning-receipts'/(request['workspace_id']+'.json')
            self.assertFalse(proof.exists())
            executor._publish_receipt(request,receipt)
            before=proof.read_bytes()
            executor._publish_receipt(request,receipt)
            self.assertEqual(proof.read_bytes(),before)
            self.assertEqual(json.loads(before)['binding'],executor._binding(request))
            other={**request,'task_id':2}
            with self.assertRaises(ProviderUnavailable):executor._publish_receipt(other,receipt)
            self.assertEqual(proof.read_bytes(),before)

class GatewayConfigTests(unittest.TestCase):
    def test_reload_checks_the_same_explicit_config_as_gateway_startup(self):
        # 既定設定を検査するとread-onlyな/run/nginx.pidへの書込みで誤って失敗する。
        import sys
        from unittest.mock import patch
        from app.provisioner_runtime import DockerRuntimeExecutor
        labs = Path(__file__).resolve().parents[2]/'labs/team-development'
        with tempfile.TemporaryDirectory() as folder:
            executor = object.__new__(DockerRuntimeExecutor)
            executor.routes_file = Path(folder)/'routes.json'
            executor.static_routes = {}
            executor.nginx_template = labs/'nginx.conf.template'
            executor.nginx_conf_out = Path(folder)/'nginx.conf'
            executor.index_html = '/index.html'
            executor.gateway_container = 'test-gateway'
            commands = []
            executor._run_docker = lambda args: commands.append(args)
            with patch.object(sys, 'path', [str(labs), *sys.path]):
                executor._write_routes_and_reload({})
            self.assertEqual(commands, [
                ['exec','test-gateway','nginx','-t','-c',str(executor.nginx_conf_out)],
                ['kill','-s','HUP','test-gateway'],
            ])

if __name__=='__main__':unittest.main()
