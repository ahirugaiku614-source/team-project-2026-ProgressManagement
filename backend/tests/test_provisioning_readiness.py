"""配備完了前の利用可能確認と、内外期限の逆転を回帰検証する。"""
import secrets
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
from app.provisioner_runtime import DockerRuntimeExecutor, build_remote_provisioner_driver
from app.submission_provider import ProviderUnavailable
from app.submission_rpc import RPCKeys
from app.submission_rpc import CollectorRPCServer,pack,unpack,canonical,MAX_REQUEST,MAX_RESPONSE
from app.collector_readiness import REQUEST_DOMAIN,RESPONSE_DOMAIN
from app.submission_scope import SubmissionTarget
from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import threading
import time


class ReadinessRegressionTests(unittest.TestCase):
    def test_probe_timeout_reports_only_allowlisted_stage(self):
        executor, request = self.fixture()
        executor.collector_client_uid = 2000
        executor.readiness_client_settings = '/fixture/settings.json'
        executor._collector_spec = Mock(return_value=(
            request['workspace_id'], 2001, None, None, None, None, {'target': {}}))
        executor._run_command = Mock(side_effect=subprocess.TimeoutExpired(
            'fixture', 5, stderr=b'collector-stage imports 0\ncollector-stage exchange 2100\nfixture-secret'))
        with self.assertLogs('app.provisioner_runtime', level='WARNING') as events:
            self.assertFalse(executor._collector_ready(request))
        self.assertIn('stage=exchange elapsed_ms=2100', events.output[0])
        self.assertNotIn('fixture-secret', events.output[0])
        args = executor._run_command.call_args
        self.assertEqual(args.kwargs['timeout'], 5)
        script = args.args[0][args.args[0].index('-c') + 1]
        compile(script, '<readiness>', 'exec')
        self.assertLess(script.index('from sqlalchemy import text'),
                        script.index('signal.setitimer'))

    def fixture(self):
        executor=object.__new__(DockerRuntimeExecutor)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        executor.routes_file = Path(directory.name) / 'routes.json'
        executor.prefix='readiness-test';executor.collector_image='collector-fixed'
        executor.collector_root='/fixture';executor.rootless_helper_image=None
        executor.readiness_client_container='fixture-backend'
        executor.runner=Mock();executor.settings={}
        executor.backend_collector_sockets_root='/run/collector'
        executor._run_docker=Mock(return_value=SimpleNamespace(returncode=1,stdout=''))
        executor.build_docker_run_args=Mock(return_value=['run','editor'])
        executor._provision_collector=Mock(return_value='/run/collector/collect.sock')
        request={'workspace_id':str(uuid4()),'basis_id':str(uuid4()),'member_id':1,
                 'team_id':1,'project_id':1,'task_id':1,'source_generation':1}
        return executor,request

    def test_unavailable_readiness_never_publishes_routes_or_receipt(self):
        executor,request=self.fixture()
        executor._await_readiness=Mock(side_effect=ProviderUnavailable('Not ready'))
        executor._write_routes_and_reload=Mock();executor._publish_receipt=Mock()
        with self.assertRaises(ProviderUnavailable):executor.provision(request)
        executor._write_routes_and_reload.assert_not_called()
        executor._publish_receipt.assert_not_called()

    def test_readiness_precedes_routes_and_completed_receipt(self):
        executor,request=self.fixture();events=[]
        executor._await_readiness=lambda *args:events.append('readiness')
        executor._write_routes_and_reload=lambda *args:events.append('routes')
        executor._publish_receipt=lambda *args:events.append('receipt')
        executor.provision(request)
        self.assertEqual(events,['readiness','routes','readiness','receipt'])

    def test_readiness_lost_during_route_reload_never_publishes_receipt(self):
        executor,request=self.fixture()
        executor._await_readiness=Mock(side_effect=[None,ProviderUnavailable('Readiness lost')])
        executor._write_routes_and_reload=Mock();executor._publish_receipt=Mock()
        with self.assertRaises(ProviderUnavailable):executor.provision(request)
        executor._write_routes_and_reload.assert_called_once();executor._publish_receipt.assert_not_called()

    def test_command_timeouts_share_the_total_operation_budget(self):
        import app.provisioner_runtime as module
        executor=object.__new__(DockerRuntimeExecutor);now=[0.0];timeouts=[]
        executor._monotonic=lambda:now[0]
        def run(*args,**kwargs):
            timeouts.append(kwargs['timeout']);now[0]+=20
            return SimpleNamespace(returncode=0)
        executor.runner=run
        @module.bounded_runtime(50)
        def operation(self):
            self._run_docker(['inspect','one']);self._run_docker(['inspect','two']);self._run_docker(['inspect','three'])
        with self.assertRaises(ProviderUnavailable):operation(executor)
        self.assertEqual(timeouts,[45,30,10])

    def test_missing_authenticated_client_configuration_is_not_ready(self):
        executor,request=self.fixture();executor.readiness_client_container=None
        executor._write_routes_and_reload=Mock();executor._publish_receipt=Mock()
        with self.assertRaises(ProviderUnavailable):executor.provision(request)
        executor._run_docker.assert_not_called()
        executor._write_routes_and_reload.assert_not_called();executor._publish_receipt.assert_not_called()

    def test_collector_metadata_resolution_does_not_create_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);collector=root/'absent-collector'
            executor=DockerRuntimeExecutor({'docker_network':'fixture-network','standard_editor_image':'editor-fixed',
                'collector_image':'collector-fixed','workspaces_root':str(root/'workspaces'),
                'runtime_root':str(root/'runtime'),'collector_root':str(collector),
                'default_collector_keys_dir':str(root/'keys'),'default_task_folder_template':'tasks/{task_id}',
                'routes_json_out':str(root/'routes.json'),'nginx_template_path':str(root/'nginx.template'),
                'nginx_conf_out':str(root/'nginx.conf')},runner=Mock())
            _,request=self.fixture();executor._collector_spec(request)
            self.assertFalse(collector.exists())

    def test_uds_framing_budget_reserves_time_for_response_and_resets_context(self):
        import app.provisioner_runtime as module
        from app.submission_server import RPC_HANDLER_DEADLINE
        executor=object.__new__(DockerRuntimeExecutor);executor._monotonic=lambda:100
        executor._wall_clock=lambda:100;timeouts=[]
        executor.runner=lambda *args,**kwargs:timeouts.append(kwargs['timeout']) or SimpleNamespace(returncode=0)
        @module.bounded_runtime(50,rpc_seconds=60)
        def operation(self,request):return self._run_docker(['inspect','editor'])
        token=RPC_HANDLER_DEADLINE.set(106)
        try:operation(executor,{'issued_at':100})
        finally:RPC_HANDLER_DEADLINE.reset(token)
        self.assertEqual(timeouts,[4]);self.assertIsNone(module._deadline.get())

    def test_expired_lookup_queue_budget_never_starts_docker(self):
        import app.provisioner_runtime as module
        executor=object.__new__(DockerRuntimeExecutor);executor._monotonic=lambda:0
        executor._wall_clock=lambda:100;executor.runner=Mock()
        @module.bounded_runtime(8,rpc_seconds=10)
        def operation(self,request):return self._run_docker(['inspect','editor'])
        with self.assertRaises(ProviderUnavailable):operation(executor,{'issued_at':89})
        executor.runner.assert_not_called();self.assertIsNone(module._deadline.get())

    def test_verify_and_retire_commands_respect_short_rpc_budget(self):
        for operation in ('verify_alive','retire'):
            with self.subTest(operation=operation):
                executor,request=self.fixture();now=[0.0];timeouts=[]
                executor._monotonic=lambda:now[0]
                executor._write_routes_and_reload=Mock()
                def run(*args,**kwargs):
                    timeouts.append(kwargs['timeout']);now[0]+=5
                    return SimpleNamespace(returncode=0,stdout='true')
                executor.runner=run
                executor._run_docker=DockerRuntimeExecutor._run_docker.__get__(executor)
                with self.assertRaises(ProviderUnavailable):getattr(executor,operation)(request)
                self.assertEqual(timeouts,[8,3])
                executor._write_routes_and_reload.assert_not_called()

    @unittest.skipUnless(sys.platform=='linux','Provisioner RPC factory requires Linux')
    def test_provision_rpc_outlasts_docker_command_limit(self):
        keys=RPCKeys(secrets.token_bytes(32),secrets.token_bytes(32))
        with patch('app.provisioner_runtime._keys_from',return_value=(keys,secrets.token_bytes(32))):
            driver=build_remote_provisioner_driver({'endpoint':'/run/provisioner.sock','server_uid':2004},enabled=True)
        executor=object.__new__(DockerRuntimeExecutor);timeouts=[]
        executor.runner=lambda *args,**kw:timeouts.append(kw['timeout']) or SimpleNamespace(returncode=0)
        executor._run_docker(['inspect','editor'])
        self.assertGreater(driver.transport.max_timeout,timeouts[0])


class CollectorReadinessTests(unittest.TestCase):
    def setUp(self):
        self.keys=RPCKeys(secrets.token_bytes(32),secrets.token_bytes(32));self.workspace=str(uuid4())
        self.target=SubmissionTarget(1,2,3,4,'tasks/3')
        self.ledger=Mock();self.source=Mock(side_effect=AssertionError('No collection'))
        self.authorize=Mock(side_effect=AssertionError('No permit consumption'))
        self.server=CollectorRPCServer(self.keys,self.ledger,{self.target:(1,self.source)},self.authorize,
            clock=lambda:100,readiness_workspace_id=self.workspace)
        self.request={'version':1,'operation':'READINESS','workspace_id':self.workspace,
            'target':asdict(self.target),'generation':1,'nonce':str(uuid4()),'issued_at':100,'expires_at':105}

    def call(self,request=None,key=None):
        request=self.request if request is None else request
        return self.server.handle(pack(request,key or self.keys.request_key,REQUEST_DOMAIN,MAX_REQUEST))

    def test_authenticated_response_and_no_collection_or_ledger_changes(self):
        result=unpack(self.call(),self.keys.response_key,RESPONSE_DOMAIN,MAX_RESPONSE)
        self.assertEqual(result,{'binding':hashlib.sha256(canonical(self.request)).hexdigest(),'ready':True})
        self.source.assert_not_called();self.authorize.assert_not_called();self.assertEqual(self.ledger.mock_calls,[])

    def test_wrong_workspace_target_generation_and_expired_request_are_denied(self):
        for changed in ({'workspace_id':str(uuid4())},{'target':{**self.request['target'],'student_id':5}},
                        {'generation':2},{'expires_at':100},{'expires_at':106},{'generation':True}):
            with self.subTest(changed=changed),self.assertRaises(ProviderUnavailable):self.call({**self.request,**changed})
        self.assertEqual(self.ledger.mock_calls,[])

    def test_wrong_key_and_collection_domain_are_denied(self):
        with self.assertRaises(ProviderUnavailable):self.call(key=secrets.token_bytes(32))
        with self.assertRaises(ProviderUnavailable):
            self.server.handle(pack(self.request,self.keys.request_key,b'REQUEST\0',MAX_REQUEST))
        self.source.assert_not_called();self.assertEqual(self.ledger.mock_calls,[])

    def test_default_server_does_not_enable_readiness(self):
        self.server.readiness_workspace_id=None
        with self.assertRaises(ProviderUnavailable):self.call()


@unittest.skipUnless(sys.platform=='linux','Requires Linux UDS peer credentials')
class ActualCollectorReadinessTests(unittest.TestCase):
    def test_configured_collector_real_uds_preserves_replay_ledger(self):
        from app.submission_collector import configured_server
        from app.submission_authorization import CollectorAuthorizationVerifier
        from app.submission_ledger import SQLiteReplayLedger
        from app.submission_uds import UnixSocketTransport
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'source';source.mkdir(mode=0o700)
            keys=RPCKeys(secrets.token_bytes(32),secrets.token_bytes(32));auth=secrets.token_bytes(32)
            for name,key in [('request',keys.request_key),('response',keys.response_key)]:
                path=root/(name+'.key');path.write_bytes(key);path.chmod(0o600)
            ledger=root/'ledger.sqlite';SQLiteReplayLedger.provision(ledger)
            target=SubmissionTarget(1,2,3,4,'tasks/3');workspace=str(uuid4())
            verifier=CollectorAuthorizationVerifier(auth,'test-col',target,1,workspace_id=workspace)
            server=configured_server(endpoint=str(root/'collect.sock'),client_uid=os.geteuid(),client_gid=os.getegid(),
                ledger_path=str(ledger),request_key_file=str(root/'request.key'),response_key_file=str(root/'response.key'),
                root=str(source),target=target,owner_uid=os.geteuid(),generation=1,authorize=verifier,enabled=True)
            before=hashlib.sha256(ledger.read_bytes()).hexdigest();server.start();errors=[]
            try:
                def serve():
                    try:server.serve_once()
                    except Exception as error:errors.append(type(error).__name__)
                worker=threading.Thread(target=serve);worker.start()
                now=int(time.time());request={'version':1,'operation':'READINESS','workspace_id':workspace,
                    'target':asdict(target),'generation':1,'nonce':str(uuid4()),'issued_at':now,'expires_at':now+5}
                client=UnixSocketTransport(str(root/'collect.sock'),os.geteuid(),enabled=True)
                raw=client.exchange(pack(request,keys.request_key,REQUEST_DOMAIN,MAX_REQUEST),timeout=1,max_response=MAX_RESPONSE+4)
                result=unpack(raw,keys.response_key,RESPONSE_DOMAIN,MAX_RESPONSE)
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive());self.assertEqual(errors,[])
                self.assertEqual(result,{'binding':hashlib.sha256(canonical(request)).hexdigest(),'ready':True})
                # 正しく署名された別対象でもreadinessを返さず、台帳を消費しない。
                denied={**request,'target':{**request['target'],'student_id':5},'nonce':str(uuid4())}
                worker=threading.Thread(target=serve);worker.start()
                with self.assertRaises(ProviderUnavailable):
                    client.exchange(pack(denied,keys.request_key,REQUEST_DOMAIN,MAX_REQUEST),timeout=1,max_response=MAX_RESPONSE+4)
                worker.join(timeout=2);self.assertFalse(worker.is_alive())
                self.assertEqual(errors,['ProviderUnavailable'])
                self.assertEqual(hashlib.sha256(ledger.read_bytes()).hexdigest(),before)
                self.assertEqual(list(source.iterdir()),[])
            finally:server.close()


if __name__=='__main__':unittest.main()
