"""配置の実データ契約を検査する。Compose JSON化だけを使い、daemonは起動しない。"""
import contextlib
import json
import os
from pathlib import Path,PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
try:
    import yaml
except ImportError:
    yaml=None
import test_native_settings as fixtures
from native_settings import generate,write_bundle
import install_native_configs

ROOT=Path(__file__).resolve().parent
COMPOSE=[ROOT/name for name in ('compose.yaml','stage10.yaml','stage10c.yaml','stage10d.yaml')]


def composed(overrides=None):
    """秘密設定や.envを読まず、合成値だけを実Compose CLIへ渡す。"""
    names=set().union(*(set(re.findall(r'\$\{([A-Z_0-9]+)',p.read_text(encoding='utf-8'))) for p in COMPOSE))
    env=dict(os.environ,COMPOSE_DISABLE_ENV_FILE='1')
    for index,name in enumerate(sorted(names),1):
        env[name]=str(1000+index) if name.endswith(('_UID','_GID','_ID','_PORT')) else '/stage10-synthetic/'+name.lower()
        if name.endswith('_IMAGE'):env[name]='synthetic/image@sha256:'+'0'*64
    env['TEAM_DATABASE_URL']='postgresql://synthetic@db/stage10_synthetic_contract'
    env['TEAM_APP_ORIGIN']='https://localhost:28443'
    env.update(overrides or {})
    args=['docker','compose','--env-file',os.devnull]
    for path in COMPOSE:args+=['-f',str(path)]
    args+=['--profile','stage10-approved','--profile','stage10-isolated','config','--format','json']
    result=subprocess.run(args,env=env,capture_output=True,text=True,timeout=30)
    if result.returncode:raise AssertionError('Compose JSON validation failed; no raw configuration was logged')
    return json.loads(result.stdout)['services']


def strict_tmpfs(value):
    if not isinstance(value,list) or len(value)!=1:raise ValueError('One tmpfs specification required')
    if not re.fullmatch(r'/tmp:rw,noexec,nosuid,nodev,size=\d+m',value[0]):raise ValueError('Unexpected tmpfs security policy')


class TemplateTests(unittest.TestCase):
    @unittest.skipUnless(yaml is not None,'Requires PyYAML for offline YAML interpretation')
    def test_ingress_proposal_keeps_private_networks_internal(self):
        value=yaml.safe_load((ROOT/'compose.yaml').read_text(encoding='utf-8'))
        for name in ('manager','member-a','member-b'):
            self.assertTrue(value['networks'][name]['internal'])
        self.assertFalse(value['networks']['ingress']['internal'])
        self.assertEqual(value['networks']['ingress']['driver_opts']['com.docker.network.bridge.enable_ip_masquerade'],'false')

    @unittest.skipUnless(yaml is not None,'Requires PyYAML for offline YAML interpretation')
    def test_postgres_init_client_uses_default_private_socket(self):
        # 公式entrypointはPGHOSTを消去する。サーバーもlibpq既定のsocketへ揃え、
        # RO rootの例外は専用UID/GID所有0700の小さなtmpfsだけに限定する。
        db=yaml.safe_load((ROOT/'stage10c.yaml').read_text(encoding='utf-8'))['services']['db']
        socket=next(value.split('=',1)[1] for value in db['command'] if value.startswith('unix_socket_directories='))
        self.assertEqual(socket,'/run/postgresql')
        self.assertTrue(db['read_only'])
        self.assertEqual(db['tmpfs'][1],'/run/postgresql:rw,noexec,nosuid,nodev,size=1m,uid=${POSTGRES_UID:?非rootDB UID},gid=${POSTGRES_GID:?DB GID},mode=0700')

    @unittest.skipUnless(yaml is not None,'Requires PyYAML for offline YAML interpretation')
    def test_all_stage10_yaml_tmpfs_are_single_strings(self):
        class Loader(yaml.SafeLoader):pass
        Loader.add_constructor('!override',lambda loader,node:loader.construct_sequence(node))
        def walk(value):
            if isinstance(value,dict):
                for key,item in value.items():
                    if key=='tmpfs':
                        if len(item)==2:
                            self.assertEqual(value.get('command'),['postgres','-c','unix_socket_directories=/run/postgresql'])
                            strict_tmpfs(item[:1])
                            self.assertEqual(item[1],'/run/postgresql:rw,noexec,nosuid,nodev,size=1m,uid=${POSTGRES_UID:?非rootDB UID},gid=${POSTGRES_GID:?DB GID},mode=0700')
                        else:strict_tmpfs(item)
                    else:walk(item)
            elif isinstance(value,list):
                for item in value:walk(item)
        for path in ROOT.glob('*.yaml'):walk(yaml.load(path.read_text(encoding='utf-8'),Loader=Loader))
        # 修正前の未引用flow形式が6要素になることも確認し、検査の空振りを防ぐ。
        broken=yaml.safe_load('tmpfs: [/tmp:rw,noexec,nosuid,nodev,size=64m]')['tmpfs']
        with self.assertRaises(ValueError):strict_tmpfs(broken)

    def test_generated_prepare_and_connected_temp_paths(self):
        fixture=fixtures.NativeSettingsTests();fixture.setUp()
        for configs in (generate(fixture.fixture,fixture.ids),generate(fixture.fixture,fixture.ids,fixture.bases)):
            text=configs['nginx.conf']
            for directive,location in {'client_body_temp_path':'/tmp/client','proxy_temp_path':'/tmp/proxy',
                'fastcgi_temp_path':'/tmp/fastcgi','uwsgi_temp_path':'/tmp/uwsgi','scgi_temp_path':'/tmp/scgi'}.items():
                self.assertRegex(text,rf'\b{directive}\s+{re.escape(location)};')
            self.assertNotIn('/var/cache/nginx',text)
            self.assertIn('access_log off;',text)


@unittest.skipUnless(shutil.which('docker'),'Requires Docker Compose config CLI; no daemon needed')
class ComposeTests(unittest.TestCase):
    def test_only_tls_gateway_joins_ingress_proposal(self):
        services=composed()
        self.assertIn('ingress',services['gateway']['networks'])
        for name,service in services.items():
            if name!='gateway':self.assertNotIn('ingress',service.get('networks',{}))
        self.assertEqual(len(services['gateway']['ports']),1)
        self.assertEqual(services['gateway']['ports'][0]['host_ip'],'127.0.0.1')
        self.assertEqual(services['gateway']['ports'][0]['target'],8443)

    def test_postgres_init_socket_matches_merged_server(self):
        db=composed()['db']
        self.assertIn('unix_socket_directories=/run/postgresql',db['command'])
        uid,gid=db['user'].split(':')
        self.assertEqual(db['tmpfs'][1],f'/run/postgresql:rw,noexec,nosuid,nodev,size=1m,uid={uid},gid={gid},mode=0700')
        self.assertTrue(db['read_only'])
        self.assertEqual(db['cap_drop'],['ALL'])

    def test_merged_tmpfs_sizes_and_flags(self):
        services=composed()
        expected={'backend':128,'db':64,'workspace-a':32,'workspace-b':32,'collector-a':16,'collector-b':16,
            'member-a':64,'member-b':64,'gateway':16}
        for name,size in expected.items():
            actual=services[name]['tmpfs']
            if name=='db':
                self.assertEqual(len(actual),2)
                actual=actual[:1]
            self.assertEqual(actual,[f'/tmp:rw,noexec,nosuid,nodev,size={size}m'],name)

    def test_isolation_and_groups_survive_merge(self):
        services=composed()
        for name,service in services.items():
            self.assertTrue(service['read_only'],name)
            self.assertEqual(service['cap_drop'],['ALL'],name)
            self.assertNotIn('0',service['user'].split(':'),name)
        self.assertEqual(len(services['backend']['group_add']),2)
        self.assertEqual(len(set(services['backend']['group_add'])),2)
        for name in ('collector-a','collector-b','workspace-a','workspace-b'):
            self.assertEqual(services[name]['network_mode'],'none')
        self.assertFalse(any('firebase' in v['target'].lower() for v in services['backend']['volumes']))

    def test_installed_socket_settings_match_actual_compose_mount_and_command(self):
        fixture=fixtures.NativeSettingsTests();fixture.setUp()
        configs=generate(fixture.fixture,fixture.ids,fixture.bases)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'layout';root.mkdir();bundle=Path(directory)/'bundle'
            parents=['manager/config','a/config','b/config','gateway/config','a/collector-config','b/collector-config','a/editor-config','b/editor-config']
            entries={}
            for parent in parents:
                (root/parent).mkdir(parents=True)
                role=parent.split('/')[0];uid=fixture.ids[role]
                entries[parent]={'uid':uid,'gid':uid,'mode':'0o700'}
            (root/'layout.json').write_text(json.dumps({'version':1,'entries':entries}))
            write_bundle(bundle,configs)
            original=Path.lstat
            def metadata(path,*args,**kwargs):
                value=original(path,*args,**kwargs)
                # Windowsでは所有者・modeの保証をしない。ここでは設置先とchown要求を
                # 検証するため、入力ファイルのprivate属性だけを明示fixtureにする。
                if path.parent==bundle:
                    value=os.stat_result((value.st_mode & ~0o077,*tuple(value)[1:]))
                return value
            with patch('audit_layout.audit'),patch.object(Path,'lstat',metadata),\
                    patch.object(os,'O_NOFOLLOW',getattr(os,'O_NOFOLLOW',0),create=True),\
                    patch.object(os,'chown',create=True) as change_owner:
                install_native_configs.install(root,bundle,'connected')
            generated=root/'gateway/config/stage10d-connected/socket-gateway.json'
            change_owner.assert_any_call(generated,fixture.ids['gateway'],fixture.ids['gateway'])
            services=composed({'EDITOR_SOCKET_GATEWAY_SETTINGS':str(generated.parent)})
            gateway=services['session-gateway'];command=gateway['command']
            path=PurePosixPath(command[command.index('--settings')+1])
            mount=next(v for v in gateway['volumes'] if v['target']=='/run/workspace-config')
            actual=Path(mount['source'])/str(path.relative_to(mount['target']))
            self.assertEqual(actual.resolve(),generated.resolve())
            self.assertTrue(mount['read_only']);self.assertFalse(mount['bind']['create_host_path'])
            settings=json.loads(actual.read_text())
            self.assertEqual(settings,configs['socket-gateway.json'])
            from app.editor_socket_gateway import SocketGateway
            SocketGateway(settings['targets'],settings['origin'],lambda *_:False,upstream_cookie_names=settings['upstream_cookie_names'])


class EditorCookieProxyTests(unittest.TestCase):
    def test_browser_supplied_base_does_not_duplicate_cookie_workspace(self):
        # code-serverのinline JSがhrefを補完すると、upstreamは既にworkspace限定の
        # Pathを返す。HTTPクライアントでhrefを空にした場合とは両方を区別する。
        from render_gateway import render
        a='11111111-1111-4111-8111-111111111111'
        b='22222222-2222-4222-8222-222222222222'
        text=render((ROOT/'nginx.conf.template').read_text(encoding='utf-8'),a,b)
        for workspace in (a,b):
            block=text.split('location /code-server/'+workspace+'/ {',1)[1].split('\n    }',1)[0]
            source,destination=re.search(r'proxy_cookie_path\s+(\S+)\s+(\S+);',block).groups()
            def rewritten(path):
                if source.startswith('~'):
                    return re.sub(source[1:],lambda _:destination,path,count=1)
                return destination+path[len(source):] if path.startswith(source) else path
            scoped='/code-server/'+workspace
            self.assertEqual(rewritten('/'),scoped+'/')
            self.assertEqual(rewritten(scoped),scoped)
            self.assertEqual(rewritten(scoped+'/'),scoped+'/')

    def test_both_members_keep_auth_gate_and_tls_only_editor_cookie(self):
        template=(ROOT/'nginx.conf.template').read_text(encoding='utf-8')
        for label in ('A','B'):
            marker='location /code-server/${WORKSPACE_'+label+'_ID}/ {'
            block=template.split(marker,1)[1].split('\n    }',1)[0]
            self.assertIn('auth_request /_editor_'+label.lower()+'_auth;',block)
            self.assertIn('proxy_cookie_path ~^/$ /code-server/${WORKSPACE_'+label+'_ID}/;',block)
            self.assertIn('proxy_cookie_flags code-server-session secure httponly;',block)
            self.assertIn('proxy_set_header X-Forwarded-Proto https;',block)
            self.assertIn('proxy_set_header X-Forwarded-Host $http_host;',block)
        self.assertNotIn('location /static/',template)
        self.assertNotIn('location /_static/',template)

    def test_nginx_strips_internal_headers_and_does_not_rewrite_all_503_to_401(self):
        for name in ('nginx.conf.template', 'nginx.prepare.conf.template'):
            template = (ROOT / name).read_text(encoding='utf-8')
            api_block = template.split('location /api/ {', 1)[1].split('\n    }', 1)[0]
            self.assertIn('proxy_set_header X-Editor-Lease-Probe "";', api_block)
            self.assertIn('proxy_set_header X-Editor-Auth-Request "";', api_block)
        connected = (ROOT / 'nginx.conf.template').read_text(encoding='utf-8')
        self.assertNotIn('error_page 503 =401', connected)
        for label in ('a', 'b'):
            auth_block = connected.split(f'location = /_editor_{label}_auth {{', 1)[1].split('\n    }', 1)[0]
            self.assertIn('proxy_set_header X-Editor-Lease-Probe "";', auth_block)
            self.assertIn('proxy_set_header X-Editor-Auth-Request "1";', auth_block)


if __name__=='__main__':unittest.main()
