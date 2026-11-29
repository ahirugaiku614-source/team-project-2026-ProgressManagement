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
    def test_all_stage10_yaml_tmpfs_are_single_strings(self):
        class Loader(yaml.SafeLoader):pass
        Loader.add_constructor('!override',lambda loader,node:loader.construct_sequence(node))
        def walk(value):
            if isinstance(value,dict):
                for key,item in value.items():
                    if key=='tmpfs':strict_tmpfs(item)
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
    def test_merged_tmpfs_sizes_and_flags(self):
        services=composed()
        expected={'backend':128,'db':64,'workspace-a':32,'workspace-b':32,'collector-a':16,'collector-b':16,
            'member-a':64,'member-b':64,'gateway':16}
        for name,size in expected.items():
            self.assertEqual(services[name]['tmpfs'],[f'/tmp:rw,noexec,nosuid,nodev,size={size}m'],name)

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


if __name__=='__main__':unittest.main()
