import json
import hashlib
import secrets
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.editor_password_network import PasswordNetwork, network_name
from app.provisioner_rpc import (PersonalCredential, validate_personal, RemoteProvisionerDriver,
    ProvisionerRPCServer, ProvisionerAuthorizationVerifier, ProvisionedRuntime, RESPONSE_DOMAIN, MAX_FRAME)
from app.submission_rpc import RPCKeys, unpack
from app.provisioner_runtime import DockerRuntimeExecutor
from app.submission_provider import ProviderUnavailable


class PersonalNetworkTests(unittest.TestCase):
    def setUp(self):
        self.ws = str(uuid4())
        self.ids = {name:str(i)*64 for i,name in enumerate(
            ('gateway','session_gateway','other_editor','unrelated','editor'),1)}
        self.cfg = {k:self.ids[k] for k in ('gateway','session_gateway','other_editor','unrelated')}
        self.cfg['probe_image'] = 'sha256:'+'b'*64
        self.runtime=Mock(prefix='test',gateway_container='nginx',network='admin',editor_image='sha256:'+'c'*64,
                          settings={'personal_password_network': self.cfg})
        self.runtime._binding.return_value='binding'
        self.runtime._request_alias.return_value='pw-ed-'+self.ws.replace('-','')
        self.net=network_name('test',self.ws)
        self.target={'Id':self.ids['editor'],'Image':self.runtime.editor_image,'State':{'Running':True,'StartedAt':'start'},
            'RestartCount':0,
            'HostConfig':{'NetworkMode':self.net,'Privileged':False,'CapAdd':None,'CapDrop':['ALL'],
                          'PortBindings':{},'PublishAllPorts':False},
            'NetworkSettings':{'Networks':{self.net:{'NetworkID':'net-id','IPAddress':'172.16.0.5'}},
                               'Ports':{'8080/tcp':None}},
            'Config':{'Labels':{'team.provisioning.binding':'binding'}}}
        self.network={'Id':'net-id','Name':self.net,'Driver':'bridge','Scope':'local','EnableIPv6':False,
                      'Options':{'com.docker.network.bridge.gateway_mode_ipv4':'nat'},
                      'Labels':{'team.provisioning.binding':'binding','team.personal-password-network':'v1'},
                      'Containers':{self.ids[k]:{} for k in ('editor','gateway','session_gateway')}}
        self.expected_denial_result=0
        self.probes=[]
        self.roles = [{'Id':self.ids[k],'State':{'Running':True},'Name':'/nginx' if k=='gateway' else '/'+k,
                       'Image':'sha256:'+'d'*64,'Mounts':[],
                       'Config':{'Labels':{'team.provisioning.binding':'other'},
                                 'Cmd':['python','-m','app.editor_socket_gateway','--approved-isolated']},
                       'HostConfig':{'NetworkMode':'admin'},'NetworkSettings':{'Networks':{'admin':{
                           'NetworkID':'management','Aliases':['session-gateway'],'IPAddress':'172.22.0.5','GwPriority':0}}}}
                      for k in ('gateway','session_gateway','other_editor','unrelated')]
        for k,row in zip(('gateway','session_gateway'),self.roles):
            self.cfg[k+'_image']=row['Image']
            contract={name:row[name] for name in ('Config','HostConfig','Mounts')}
            self.cfg[k+'_contract']=hashlib.sha256(json.dumps(contract,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        def docker(args,check=True):
            if args[:2]==['network','inspect']:
                data=[self.network]
            elif args[0]=='inspect' and len(args)==2:
                data=[self.target]
            elif args[0]=='inspect':
                data=self.roles
            elif args[0]=='run':
                self.probes.append(args)
                return SimpleNamespace(returncode=self.expected_denial_result if args[-3]=='deny' else 0)
            else:
                self.fail('Unexpected runtime command')
            return SimpleNamespace(stdout=json.dumps(data),returncode=0)
        self.runtime._run_docker.side_effect=docker
        self.policy=PasswordNetwork(self.runtime)
        self.req={'workspace_id':self.ws}

    def test_all_pinned_sources_probed_with_expected_alias(self):
        self.assertEqual(self.policy.measure(self.req),(self.ids['editor'],'net-id','172.16.0.5','start',0))
        self.assertEqual([arg[-3] for arg in self.probes],['allow','allow','deny','deny','allow','allow'])
        for arg in self.probes:
            self.assertEqual(arg[-1],self.runtime._request_alias.return_value)
            self.assertNotIn('-v',arg)
            self.assertEqual(arg[arg.index('--cap-drop')+1],'ALL')

    def test_unexpected_member_or_published_port_refuses_before_measurement(self):
        self.network['Containers']['extra']={}
        with self.assertRaises(ProviderUnavailable): self.policy.measure(self.req)
        del self.network['Containers']['extra']
        self.target['HostConfig']['PublishAllPorts']=True
        with self.assertRaises(ProviderUnavailable): self.policy.measure(self.req)
        self.assertFalse(self.probes)

    def test_reachable_foreign_container_blocks_activation(self):
        self.expected_denial_result=2
        with self.assertRaises(ProviderUnavailable): self.policy.measure(self.req)

    def test_pinned_membership_is_checked_again_after_measurement(self):
        with patch.object(self.policy,'topology',side_effect=[
                ('container1','id','172.16.0.5'),('container2','id','172.16.0.5')]):
            with self.assertRaises(ProviderUnavailable): self.policy.measure(self.req)

    def test_credential_cannot_enter_lookup_or_repr(self):
        grant=PersonalCredential(str(uuid4()),2,'synthetic')
        self.assertNotIn('synthetic',repr(grant))
        validate_personal(grant.metadata(),provision=False)
        with self.assertRaises(ProviderUnavailable):
            validate_personal(dict(grant.metadata(),phc=grant.phc),provision=False)
        with self.assertRaises(ProviderUnavailable):
            validate_personal(dict(grant.metadata(),phc='yaml\ninvalid'),provision=True)

    def test_unsupported_legacy_mode_is_rejected(self):
        rt=object.__new__(DockerRuntimeExecutor)
        rt.editor_auth_mode='none'
        self.assertFalse(rt.supports_personal_password())

    def test_management_network_default(self):
        self.assertEqual(self.policy.participants(), self.cfg)

    def test_separate_management_network_drives_dns_probe(self):
        self.runtime.network = 'editors'
        self.cfg['management_network'] = 'admin'
        for row in self.roles[:2]:
            row['NetworkSettings']['Networks']['editors'] = {
                'NetworkID': 'editor-net', 'Aliases': [], 'IPAddress': '172.23.0.2', 'GwPriority': 0}
        original = self.policy.run.side_effect
        def docker(args, check=True):
            if args == ['inspect', self.ids['session_gateway']]:
                return SimpleNamespace(stdout=json.dumps([self.roles[1]]))
            if args[0] == 'info':
                return SimpleNamespace(stdout='["name=rootless"]')
            if args[0] == 'network':
                return SimpleNamespace(stdout='')
            return original(args, check)
        self.policy.run.side_effect = docker
        self.policy.create(self.req)
        self.assertEqual(self.probes[0][-1], '172.22.0.5')
        self.assertEqual(self.runtime.network, 'editors')

    def test_wrong_management_network_is_rejected_before_create(self):
        for name in ('missing', '', None, 'host', 'bad/name', 'admin\n'):
            with self.subTest(name=name):
                self.cfg['management_network'] = name
                with self.assertRaises(ProviderUnavailable):
                    self.policy.create(self.req)
        self.assertFalse(self.probes)

    def test_alias_on_other_network_is_insufficient(self):
        self.cfg['management_network'] = 'selected'
        for row in self.roles[:2]:
            row['NetworkSettings']['Networks']['selected'] = {
                'NetworkID': 'selected-id', 'Aliases': ['session-gateway-extra'], 'GwPriority': 0}
        with self.assertRaises(ProviderUnavailable):
            self.policy.create(self.req)
        self.assertFalse(self.probes)

    def test_shared_tcp_recovery_launch_contract_is_unchanged(self):
        rt = self.runtime
        rt.runtime_root = rt.host_runtime_root = Path('runtime')
        rt._member_workspaces_roots.return_value = (Path('ws'), Path('ws'))
        rt._request_alias.return_value = 'auto-ed-' + self.ws[:8]
        req = dict(self.req, member_id=1)
        before = DockerRuntimeExecutor.build_docker_run_args(rt, req, skip_prepare=True)
        self.cfg['management_network'] = 'other-admin'
        after = DockerRuntimeExecutor.build_docker_run_args(rt, req, skip_prepare=True)
        self.assertEqual(after, before)
        self.assertEqual(after[after.index('--network') + 1], rt.network)

    def test_network_limit_counts_preserved_assets_before_create(self):
        self.cfg['max_networks']=1
        with patch.object(self.policy,'participants',return_value=self.cfg):
            self.policy.run=Mock(side_effect=[SimpleNamespace(stdout='["name=rootless"]'),
                                              SimpleNamespace(stdout=json.dumps([self.roles[1]])),
                                              SimpleNamespace(stdout=''),SimpleNamespace(stdout='preserved\n')])
            with self.assertRaises(ProviderUnavailable): self.policy.create(self.req)
            self.assertEqual(self.policy.run.call_count,4)

    def test_unrelated_process_cannot_be_designated_session_gateway_by_name(self):
        self.roles[1]['Config']['Cmd']=['sleep','300']
        with self.assertRaises(ProviderUnavailable): self.policy.measure(self.req)
        self.assertFalse(self.probes)

    def test_uncertain_gateway_default_route_prevents_attachment(self):
        self.roles[0]['NetworkSettings']['Networks']['admin'].pop('GwPriority')
        with self.assertRaises(ProviderUnavailable): self.policy.participants()

    def test_signed_dispatch_keeps_phc_out_of_reply_receipt_and_lookup(self):
        keys=RPCKeys(secrets.token_bytes(32),secrets.token_bytes(32))
        auth=secrets.token_bytes(32)
        executor=Mock()
        executor.provision.return_value=executor.lookup.return_value=ProvisionedRuntime(
            'ws://pw-editor:8080','/run/fixture/collect.sock','fixture-editor')
        authority=ProvisionerRPCServer(keys,ProvisionerAuthorizationVerifier(auth),executor)
        replies=[]
        def exchange(frame):
            response=authority.handle(frame)
            replies.append(unpack(response,keys.response_key,RESPONSE_DOMAIN,MAX_FRAME))
            return response
        transport=SimpleNamespace(exchange=exchange)
        personal=PersonalCredential(str(uuid4()),4,'$argon2id$v=19$m=32768,t=3,p=1$'+'A'*22+'$'+'B'*43)
        spec=SimpleNamespace(workspace_id=self.ws,basis_id=str(uuid4()),member_id=2,team_id=1,
                             project_id=3,task_id=4,source_generation=1,credential=personal)
        driver=RemoteProvisionerDriver(keys,transport,auth)
        runtime=driver.provision(spec)
        self.assertEqual(driver.lookup(spec),runtime)
        sent=executor.provision.call_args.args[0]['editor_password']
        self.assertEqual(sent,{**personal.metadata(),'phc':personal.phc})
        self.assertEqual(executor.lookup.call_args.args[0]['editor_password'],personal.metadata())
        driver.recover(spec, personal.request_id)
        self.assertEqual(executor.recover.call_args.args[0]['editor_password'], sent)
        with self.assertRaises(ProviderUnavailable):
            driver.recover(spec, str(uuid4()))
        self.assertEqual(executor.recover.call_count, 1)
        for reply in replies:
            self.assertEqual(reply['editor_password'],personal.metadata())
            self.assertNotIn(personal.phc,str(reply))

    def test_activation_helper_only_mounts_target_config_and_uses_stdin(self):
        rt=object.__new__(DockerRuntimeExecutor)
        rt.settings={'personal_password_network':self.cfg}
        rt.member_uids={2:2502}
        rt.host_runtime_root=Path('fixture-runtime')
        rt._run_command=Mock(return_value=SimpleNamespace(returncode=0))
        phc='$argon2id$v=19$m=32768,t=3,p=1$'+'A'*22+'$'+'B'*43
        request = dict(self.req,member_id=2,editor_password={
            'request_id':str(uuid4()),'version':1,'phc':phc})
        rt._activate_new_password(request)
        command=rt._run_command.call_args.args[0]
        self.assertNotIn(phc,repr(command))
        self.assertEqual(command.count('-v'),1)
        self.assertEqual(command[command.index('-v')+1],
                         str(rt.host_runtime_root/self.ws/'editor-config')+':/target:rw')
        self.assertEqual(command[command.index('--user')+1],'2502:2502')
        self.assertEqual(command[command.index('--network')+1],'none')
        self.assertIn('hashed-password: '+phc+'\n',rt._run_command.call_args.kwargs['input'])
        self.assertNotIn('\npassword:',rt._run_command.call_args.kwargs['input'])
        self.check_helper(command, '48m')
        for code in (1, 137):
            rt._run_command.return_value.returncode = code
            with self.assertRaises(ProviderUnavailable):
                rt._activate_new_password(request)
        self.assertEqual(rt._run_command.call_count, 3)

    def check_helper(self, command, limit):
        self.assertIn('--rm', command)
        for option in ('--memory', '--memory-swap'):
            self.assertEqual(command.count(option), 1)
            self.assertEqual(command[command.index(option)+1], limit)

    def test_both_dirs_helper_is_bounded_and_fails_closed(self):
        rt = object.__new__(DockerRuntimeExecutor)
        rt.runtime_root, rt.collector_root = Mock(), Mock()
        rt.host_runtime_root, rt.host_collector_root = Path('runtime'), Path('collector')
        rt.rootless_helper_image = 'fixture'
        rt._run_command = Mock(return_value=SimpleNamespace(returncode=0))
        args = (self.ws, 2502, '', Path('workspaces'), {'fixture': True})
        rt._prepare_rootless_both_dirs(*args)
        self.check_helper(rt._run_command.call_args.args[0], '64m')
        for code in (1, 137):
            rt._run_command.return_value.returncode = code
            with self.assertRaises(ProviderUnavailable):
                rt._prepare_rootless_both_dirs(*args)
        self.assertEqual(rt._run_command.call_count, 3)
