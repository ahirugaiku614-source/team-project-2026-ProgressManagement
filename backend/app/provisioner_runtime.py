"""Phase 2: Linuxホスト/管理ワーカー用の実コンテナ配備ランタイムとUDS RPCサーバー。

WebバックエンドにはDockerソケットを公開せず、本モジュールのみが固定設定JSONと
署名付きUDS RPC（SO_PEERCRED + HMAC）を通じて許可されたコンテナ操作を実行する。
"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar,copy_context
from functools import wraps
import json
import hashlib
import logging
from dataclasses import asdict
import os
from pathlib import Path, PurePosixPath
import secrets
import signal
import stat
import subprocess
import re
import sys
import time
from uuid import UUID

from app.provisioner_rpc import (
    ProvisionedRuntime,
    ProvisionerAuthorizationVerifier,
    ProvisionerRPCServer,
    RemoteProvisionerDriver,
    validate_container_name,
    validate_internal_socket_path,
    validate_internal_upstream,
)
from app.submission_ledger import private_storage,private_parent
from app.submission_provider import ProviderUnavailable
from app.submission_rpc import RPCKeys, reject
from app.workspace_bootstrap import private_bytes
from app.editor_password_network import PasswordNetwork, network_name, STAGE

PROVISIONING_BUDGET_SECONDS=50
PROVISIONING_SERVER_SECONDS=55
PROVISIONING_RPC_SECONDS=60
_deadline=ContextVar('provisioning_deadline',default=None)


def bounded_runtime(seconds,rpc_seconds=None):
    def decorate(method):
        @wraps(method)
        def call(self,*args,**kwargs):
            clock=getattr(self,'_monotonic',time.monotonic)
            end=clock()+seconds
            from app.submission_server import RPC_HANDLER_DEADLINE
            handler_end=RPC_HANDLER_DEADLINE.get()
            if handler_end is not None:end=min(end,handler_end-2)
            if rpc_seconds is not None and args and isinstance(args[0],dict) and type(args[0].get('issued_at')) is int:
                # 署名済み受付時刻から待ち行列時間も差し引く。認可の有効期間は延長しない。
                left=args[0]['issued_at']+rpc_seconds-getattr(self,'_wall_clock',time.time)()-2
                end=min(end,clock()+max(0,left))
            if _deadline.get() is not None:end=min(end,_deadline.get())
            token=_deadline.set(end)
            try:
                self._remaining()
                result=method(self,*args,**kwargs)
                self._remaining()
                return result
            finally:_deadline.reset(token)
        return call
    return decorate


def _keys_from(settings):
    keys = [private_bytes(settings[name], 64) for name in ('request_key_file', 'response_key_file', 'authorization_key_file')]
    if any(not 32 <= len(key) <= 64 for key in keys) or len(set(keys)) != 3:
        reject()
    return RPCKeys(*keys[:2]), keys[2]


def build_remote_provisioner_driver(settings, *, enabled=False):
    if enabled is not True or sys.platform != 'linux':
        reject()
    from app.submission_uds import UnixSocketTransport
    keys, auth_key = _keys_from(settings)
    transport = UnixSocketTransport(
        settings['endpoint'],
        int(settings['server_uid']),
        enabled=True,
        max_request=64 * 1024,
        max_timeout=PROVISIONING_RPC_SECONDS,
    )
    return RemoteProvisionerDriver(keys, transport, auth_key)


class DockerRuntimeExecutor:
    """固定イメージ・固定ネットワーク・固定リソース制限で実code-serverコンテナを配備する。"""

    def __init__(self, settings, *, runner=subprocess.run,monotonic=time.monotonic):
        self.settings = dict(settings)
        self.runner = runner
        self._monotonic=monotonic
        self.lookup_probe = None
        if settings.get('lookup_probe_process') is True:
            from app.lookup_probe import ProbeProcess
            self.lookup_probe = ProbeProcess(settings['lookup_client_pin'])
        self.prefix = validate_container_name(settings.get('container_prefix', 'phase1-auto'))
        self.network = validate_container_name(settings['docker_network'])
        self.editor_image = str(settings.get('standard_editor_image', 'team-editor-standard:4.145.2-r1'))
        self.workspaces_root = Path(settings['workspaces_root'])
        self.host_workspaces_root = Path(settings.get('host_workspaces_root', settings['workspaces_root']))
        self.workspaces_roots_by_member = {
            int(k): Path(v) for k, v in settings.get('workspaces_roots_by_member', {}).items()
        }
        self.host_workspaces_roots_by_member = {
            int(k): Path(v) for k, v in settings.get('host_workspaces_roots_by_member', {}).items()
        }
        self.runtime_root = Path(settings['runtime_root'])
        self.host_runtime_root = Path(settings.get('host_runtime_root', settings['runtime_root']))
        self.tools_root = Path(settings['tools_root']) if settings.get('tools_root') else None
        self.host_tools_root = Path(settings['host_tools_root']) if settings.get('host_tools_root') else self.tools_root
        self.rootless_helper_image = str(settings['rootless_helper_image']) if settings.get('rootless_helper_image') else None
        self.collector_image = str(settings['collector_image']) if settings.get('collector_image') else None
        self.collector_root = Path(settings['collector_root']) if settings.get('collector_root') else None
        self.host_collector_root = Path(settings.get('host_collector_root', settings['collector_root'])) if settings.get('collector_root') else None
        self.collector_keys_by_member = {
            int(k): str(v) for k, v in settings.get('collector_keys_by_member', {}).items()
        }
        self.backend_collector_sockets_root = str(settings.get('backend_collector_sockets_root', '/run/collector-auto'))
        self.collector_client_uid = int(settings.get('collector_client_uid', 2000))
        self.task_folders = {int(k): str(v) for k, v in settings.get('task_folders', {}).items()}
        self.routes_file = Path(settings['routes_json_out'])
        self.nginx_template = Path(settings['nginx_template_path'])
        self.nginx_conf_out = Path(settings['nginx_conf_out'])
        self.gateway_container = validate_container_name(settings['gateway_container']) if settings.get('gateway_container') else None
        self.member_uids = {int(k): int(v) for k, v in settings.get('member_uids', {}).items()}
        self.static_routes = dict(settings.get('static_routes', {}))
        self.editor_auth_mode = settings.get('editor_auth_mode', 'password')
        if self.editor_auth_mode not in ('password', 'none'):
            raise ValueError('Invalid editor_auth_mode')
        self.index_html = settings.get('index_html', '/stage10d-native.html')
        self.readiness_client_container=validate_container_name(settings['readiness_client_container']) if settings.get('readiness_client_container') else None
        self.readiness_client_settings=validate_internal_socket_path(settings.get('readiness_client_settings','/run/workspace-config/settings.json'))
        self.host_collector_app_root=validate_internal_socket_path(settings['host_collector_app_root']) if settings.get('host_collector_app_root') else None

    @bounded_runtime(PROVISIONING_BUDGET_SECONDS, rpc_seconds=PROVISIONING_RPC_SECONDS)
    def password_rollout(self, req):
        self._guard_cleanup(req)
        if req["operation"] != "PASSWORD_STATUS":
            self._guard_editor_availability(req)
        from app.ready_password_runtime import handle
        return handle(self,req)

    def _member_uid(self, member_id):
        default_uid = int(self.settings.get('default_member_uid', 2000 + int(member_id)))
        uid = self.member_uids.get(int(member_id), default_uid)
        if uid <= 0 or uid > 65535:
            raise ProviderUnavailable('Invalid non-root member UID')
        return uid

    def supports_personal_password(self):
        if (self.editor_auth_mode != 'password' or not self.rootless_helper_image or not self.host_tools_root
                or not self.collector_image or not self.gateway_container
                or not re.fullmatch(r'sha256:[a-f0-9]{64}',self.editor_image)):
            return False
        try:
            PasswordNetwork(self).pins()
        except ProviderUnavailable:
            return False
        return True

    @staticmethod
    def _binding(req):
        # 名前の短縮UUIDだけでは一致証拠にならない。全対象と世代をlabelへ束縛する。
        fields=('workspace_id','basis_id','member_id','team_id','project_id','task_id','source_generation')
        return hashlib.sha256(json.dumps({k:req[k] for k in fields},sort_keys=True).encode()).hexdigest()

    def lookup(self, req):
        """実行結果不明時も、既存の証拠だけを読む。"""
        return self.lookup_and_reply(req, lambda runtime: runtime)

    @bounded_runtime(8, rpc_seconds=10)
    def lookup_and_reply(self, req, reply):
        """照会ごとに監視し、署名生成後の最終照合まで応答を公開しない。"""
        ws = str(UUID(req['workspace_id']))
        proof = self.routes_file.parent / 'provisioning-receipts' / (ws + '.json')
        paths = (self.routes_file, proof)
        fd = None
        try:
            try:
                before = self._lookup_revision(paths)
            except FileNotFoundError:
                return reply(None)
            if sys.platform == 'linux':
                # 同じ内容・inodeへの復元も検出。監視不能やキューあふれは拒否する。
                import ctypes
                libc = ctypes.CDLL(None)
                fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
                if fd < 0:
                    fd = None
                    raise ProviderUnavailable('Lookup watch unavailable')
                # IN_DONT_FOLLOW | IN_DELETE_SELF | IN_MOVE_SELF
                move = 0x02000C00
                for path in paths:
                    # 親自体の差替え、および対象の書込み・属性変更・置換を監視する。
                    for item, mask in ((path.parent, move), (path, move | 0x06)):
                        if libc.inotify_add_watch(fd, os.fsencode(item), mask) < 0:
                            raise ProviderUnavailable('Lookup watch unavailable')
                if before != self._lookup_revision(paths):
                    raise ProviderUnavailable('Lookup evidence changed')
            result = reply(self._lookup_runtime(req))
            if before != self._lookup_revision(paths):
                raise ProviderUnavailable('Lookup evidence changed')
            if fd is not None:
                try:
                    os.read(fd, 4096)
                except BlockingIOError:
                    return result
                raise ProviderUnavailable('Lookup evidence changed')
            return result
        except OSError as exc:
            raise ProviderUnavailable('Lookup evidence unavailable') from exc
        finally:
            if fd is not None:
                os.close(fd)

    @staticmethod
    def _lookup_revision(paths):
        result = []
        for path in paths:
            parent = path.parent.lstat()
            if not stat.S_ISDIR(parent.st_mode):
                raise ProviderUnavailable('Invalid lookup directory')
            s = path.lstat()
            if not stat.S_ISREG(s.st_mode):
                raise ProviderUnavailable('Invalid lookup file')
            result.append((parent.st_dev, parent.st_ino, s.st_dev, s.st_ino,
                           s.st_ctime_ns, s.st_mtime_ns, s.st_size))
        return tuple(result)

    @bounded_runtime(8)
    def _lookup_runtime(self, req, *, stopped_editor_id=None):
        """実行中の管理操作の残り時間と、この照合自身の8秒上限の両方を守る。"""
        ws=str(UUID(req['workspace_id']))
        if not self.collector_image:return None
        names=[self._container_name(ws),self._collector_container_name(ws)]
        result=self._run_docker(['inspect',*names],check=False)
        if result.returncode!=0:return None
        rows=json.loads(result.stdout)
        if len(rows)!=2:return None
        warm = getattr(self, 'lookup_probe', None) is not None and req.get('operation') == 'LOOKUP'
        if warm:
            from app.lookup_probe import running_pair
            before = running_pair(rows, names)
        uid=self._member_uid(req['member_id'])
        editor_image = rows[0].get('Config', {}).get('Image')
        if not editor_image or editor_image not in (self.editor_image, self.settings.get('editor_image')):
            return None
        for row,name,image in zip(rows,names,(editor_image,self.collector_image)):
            running = row.get('State', {}).get('Running')
            if stopped_editor_id is not None and name == names[0]:
                if (req['operation'] not in ('CLEANUP_INSPECT', 'CLEANUP_APPLY')
                        or req['suspension']['container_id'] != stopped_editor_id
                        or row['Id'] != stopped_editor_id or running is not False
                        or row['State']['Status'] != 'exited'):
                    return None
            elif not running:
                return None
            if (row.get('Name')!='/'+name
                    or row.get('Config',{}).get('Image')!=image
                    or row['Config'].get('User')!=f'{uid}:{uid}'
                    or row['Config'].get('Labels',{}).get('team.provisioning.binding')!=self._binding(req)
                    or row.get('HostConfig',{}).get('ReadonlyRootfs') is not True):return None
        upstream=f'ws://{self._request_alias(req)}:8080'
        try:
            routes = self.routes_file.read_bytes()
        except FileNotFoundError:
            return None
        if json.loads(routes).get(ws)!=upstream:return None
        endpoint=str(PurePosixPath(self.backend_collector_sockets_root)/ws/'socket'/'collect.sock')
        runtime=ProvisionedRuntime(validate_internal_upstream(upstream),validate_internal_socket_path(endpoint),names[0])
        proof=self.routes_file.parent/'provisioning-receipts'/f'{ws}.json'
        # routeファイルだけではreload完了の証拠にならない。全処理後の完了記録も照合する。
        try:
            data = private_bytes(str(proof),4096) if sys.platform=='linux' else proof.read_bytes()
        except FileNotFoundError:
            return None
        if json.loads(data)!=self._receipt_body(req,runtime,editor_image):return None
        if 'editor_password' in req:
            PasswordNetwork(self).topology(req, stopped_editor_id=stopped_editor_id)
        if stopped_editor_id is not None:
            if not self._collector_ready(req):
                return None
        else:
            self._await_readiness(req,runtime,editor_image)
            if warm:
                after = json.loads(self._run_docker(['inspect', *names]).stdout)
                if running_pair(after, names) != before:
                    raise ProviderUnavailable('Collector or Editor changed during readiness')
        # 内部照会でも、準備確認前後の経路と完了記録の内容が一致すること。
        current = private_bytes(str(proof),4096) if sys.platform=='linux' else proof.read_bytes()
        if current != data or self.routes_file.read_bytes() != routes:
            raise ProviderUnavailable('Lookup evidence changed during readiness')
        return runtime

    @staticmethod
    def _private_network_permissions(host):
        return not host['GroupAdd'] and not host['PortBindings'] and not host['PublishAllPorts']

    def _check_recovery_containers(self, req, *, stopped_editor_id=None):
        ws = req['workspace_id']
        editor = self.build_docker_run_args(req, skip_prepare=True)
        collector = self._collector_run_args(req)
        names = [self._container_name(ws), self._collector_container_name(ws)]
        rows = json.loads(self._run_docker(['inspect', *names]).stdout)
        images = json.loads(self._run_docker(['image', 'inspect', self.editor_image, self.collector_image]).stdout)
        if len(rows) != 2 or len(images) != 2:
            raise ProviderUnavailable('Missing recovery containers or images')
        for row, image, name, args, ref in zip(rows, images, names, [editor, collector],
                                               [self.editor_image, self.collector_image]):
            config, host = row['Config'], row['HostConfig']
            image_config = image['Config']
            def option(key):
                return args[args.index(key) + 1]
            mounts = {}
            for index, arg in enumerate(args):
                if arg == '-v':
                    source, dest, mode = args[index + 1].split(':')
                    mounts[dest] = (source, mode.split(',')[0] == 'rw')
            actual = {m['Destination']: (m['Source'], m['RW']) for m in row['Mounts']
                      if m['Type'] == 'bind' and m['Propagation'] == 'rprivate'}
            env = dict(v.split('=', 1) for v in image_config.get('Env') or [])
            env.update(v.split('=', 1) for i, v in enumerate(args) if i and args[i-1] == '-e')
            network = option('--network')
            nets = row['NetworkSettings']['Networks']
            cmd = args[args.index(ref) + 1:]
            entry = [option('--entrypoint')] if '--entrypoint' in args else image_config.get('Entrypoint')
            stopped_target = (stopped_editor_id is not None and name == names[0] and row['Id'] == stopped_editor_id
                              and row['State']['Status'] == 'exited')
            if not (row['Name'] == '/' + name and (row['State']['Running'] is True or stopped_target)
                    and row['Image'] == image['Id'] and config['Image'] == ref
                    and config['User'] == option('--user') and config['Labels'].get('team.provisioning.binding') == self._binding(req)
                    and config['Entrypoint'] == entry and config['Cmd'] == cmd
                    and sorted(config['Env']) == sorted(k+'='+v for k,v in env.items())
                    and host['ReadonlyRootfs'] and not host['Privileged'] and not host['CapAdd']
                    and self._private_network_permissions(host)
                    and host['CapDrop'] == ['ALL'] and not host['Devices'] and not host.get('DeviceRequests')
                    and host['SecurityOpt'] == ['no-new-privileges:true'] and not host['PidMode']
                    and not host['UsernsMode'] and host['IpcMode'] == 'private'
                    and host['NetworkMode'] == network and set(nets) == {network}
                    and ('--network-alias' not in args or option('--network-alias') in nets[network]['Aliases'])
                    and host['Tmpfs'] == dict([option('--tmpfs').split(':', 1)])
                    and actual == mounts and len(row['Mounts']) == len(mounts)
                    and host['PidsLimit'] == int(option('--pids-limit'))
                    and host['Memory'] == int(option('--memory')[:-1]) * 1024**2):
                raise ProviderUnavailable('Recovery container mismatch')
        ids = tuple(row['Id'] for row in rows)
        if len(set(ids)) != 2 or any(not re.fullmatch(r'[0-9a-f]{64}', cid) for cid in ids):
            raise ProviderUnavailable('Recovery container ID mismatch')
        return ids

    @bounded_runtime(PROVISIONING_BUDGET_SECONDS, rpc_seconds=PROVISIONING_RPC_SECONDS)
    def recover(self, req):
        self._guard_cleanup(req)
        self._guard_editor_availability(req)
        self.require_readiness_configuration()
        ws = str(UUID(req['workspace_id']))
        runtime = ProvisionedRuntime(
            f'ws://{self._request_alias(req)}:8080',
            str(PurePosixPath(self.backend_collector_sockets_root) / ws / 'socket' / 'collect.sock'),
            self._container_name(ws))
        ids = self._check_recovery_containers(req)
        proof = self.routes_file.parent / 'provisioning-receipts' / (ws + '.json')
        if os.path.lexists(proof):
            if self.lookup(req) != runtime:
                raise ProviderUnavailable('Existing receipt mismatch')
            return
        if 'editor_password' in req:
            self._recover_personal(req, runtime, ids)
            return
        routes = json.loads(self.routes_file.read_text())
        if routes.get(ws) != runtime.editor_upstream:
            raise ProviderUnavailable('Registered recovery route mismatch')
        self._await_readiness(req, runtime)
        self._confirm_gateway(routes)
        self._check_recovery_containers(req)
        self._await_readiness(req, runtime)
        if json.loads(self.routes_file.read_text()) != routes:
            raise ProviderUnavailable('Recovery routes changed')
        self._remaining()
        self._publish_receipt(req, runtime)

    def _recover_personal(self, req, runtime, ids):
        from app.provisioner_rpc import validate_personal
        from app.ready_password_runtime import COOKIE

        credential = req['editor_password']
        validate_personal(credential, provision=True)
        if credential['request_id'] != req['request_id']:
            raise ProviderUnavailable('Personal recovery request mismatch')

        network = PasswordNetwork(self)
        pins = network.pins()
        topology = network.measure(req, ready=True)
        if topology[0] != ids[0]:
            raise ProviderUnavailable('Personal recovery Editor ID mismatch')

        def verify_password():
            source = self.host_runtime_root / req['workspace_id'] / 'editor-config'
            script = """import hmac,os,stat,sys
with os.fdopen(os.open('/data/config.yaml',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
 st=os.fstat(f.fileno())
 if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_uid!=os.getuid() or st.st_mode&0o077:
  sys.exit(1)
 sys.exit(0 if hmac.compare_digest(f.read(4097),sys.stdin.buffer.read(4097)) else 1)
"""
            uid = self._member_uid(req['member_id'])
            base = ['docker', 'run', '--rm', '-i', '--log-driver', 'none', '--pull', 'never',
                    '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
                    '--pids-limit', '16', '--memory', '64m', '--user', f'{uid}:{uid}']
            python = ['--entrypoint', 'python', pins['probe_image'], '-IBc']
            config = self._run_command(
                base + ['--network', 'none', '--mount', f'type=bind,src={source},dst=/data,readonly']
                + python + [script], input=self._personal_config(credential['phc']),
                capture_output=True, text=True, timeout=5)
            if config.returncode != 0:
                raise ProviderUnavailable('Personal recovery configuration mismatch')
            live = self._run_command(
                base + ['--network', 'container:' + pins['gateway']] + python
                + [COOKIE, topology[2], self._request_alias(req)],
                input=json.dumps([credential['phc']] * 2),
                capture_output=True, text=True, timeout=6)
            if live.returncode != 0 or live.stdout.strip() != '[true, true]':
                raise ProviderUnavailable('Personal recovery credential not accepted')

        verify_password()
        self._await_readiness(req, runtime)
        routes = json.loads(self.routes_file.read_text())
        ws = req['workspace_id']
        if routes.get(ws) not in (None, runtime.editor_upstream):
            raise ProviderUnavailable('Personal recovery route mismatch')
        if self._check_recovery_containers(req) != ids or network.topology(req) != topology:
            raise ProviderUnavailable('Personal recovery identity changed')
        self._write_routes_and_reload({ws: runtime.editor_upstream}, expected=routes)
        self._confirm_gateway({**routes, ws: runtime.editor_upstream})
        self._await_readiness(req, runtime)
        verify_password()
        if (self._check_recovery_containers(req) != ids or network.topology(req) != topology
                or json.loads(self.routes_file.read_text()) != {**routes, ws: runtime.editor_upstream}):
            raise ProviderUnavailable('Personal recovery evidence changed')
        self._remaining()
        self._publish_receipt(req, runtime)

    def _receipt_body(self,req,runtime,editor_image=None):
        receipt = {'version':1,'binding':self._binding(req),'editor_image':editor_image or self.editor_image,
                   'collector_image':self.collector_image,'runtime':asdict(runtime)}
        if 'editor_password' in req:
            receipt['editor_password'] = {k:req['editor_password'][k] for k in ('version','request_id')}
        return receipt

    def _publish_receipt(self,req,runtime):
        """fsync済みの完了記録だけを排他的に公開し、既存証拠は上書きしない。"""
        parent=self.routes_file.parent/'provisioning-receipts'
        parent.mkdir(mode=0o700,exist_ok=True)
        final=parent/(str(UUID(req['workspace_id']))+'.json')
        if sys.platform=='linux':private_parent(final)
        body=json.dumps(self._receipt_body(req,runtime),sort_keys=True).encode()
        temporary=parent/('pending-'+secrets.token_hex(16)+'.json')
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as stream:
            stream.write(body);stream.flush();os.fsync(stream.fileno())
        self._remaining()
        try:os.link(temporary,final)
        except FileExistsError:
            existing=private_bytes(str(final),4096) if sys.platform=='linux' else final.read_bytes()
            if existing!=body:raise ProviderUnavailable('Provisioning receipt conflict')
        # 削除するのは直前に排他作成した、自分の一時メタデータだけ。
        temporary.unlink()
        if sys.platform=='linux':
            directory=os.open(parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(directory)
            finally:os.close(directory)
        self._remaining()

    def _container_name(self, workspace_id):
        ws = str(UUID(workspace_id))
        return validate_container_name(f'{self.prefix}-editor-{ws[:12]}')

    def _collector_container_name(self, workspace_id):
        ws = str(UUID(workspace_id))
        return validate_container_name(f'{self.prefix}-col-{ws[:12]}')

    def _member_workspaces_roots(self, member_id):
        mid = int(member_id)
        ws_root = self.workspaces_roots_by_member.get(mid, self.workspaces_root)
        host_ws_root = self.host_workspaces_roots_by_member.get(mid, self.host_workspaces_roots_by_member.get(mid) or (ws_root if mid in self.workspaces_roots_by_member else self.host_workspaces_root))
        return ws_root, host_ws_root

    def _alias_name(self, workspace_id):
        ws = str(UUID(workspace_id))
        return f'auto-ed-{ws[:8]}'

    def _request_alias(self, req):
        if 'editor_password' in req:
            return 'pw-ed-' + UUID(req['workspace_id']).hex
        return self._alias_name(req['workspace_id'])

    def _run_docker(self, args, *, check=True):
        res = self._run_command(['docker', *args], capture_output=True, text=True, timeout=45)
        if check and res.returncode != 0:
            raise ProviderUnavailable('Container runtime command failed')
        return res

    def _remaining(self,limit=45):
        end=_deadline.get()
        remaining=limit if end is None else min(limit,end-getattr(self,'_monotonic',time.monotonic)())
        if remaining<=0:raise ProviderUnavailable('Provisioning execution deadline exceeded')
        return remaining

    def _run_command(self,args,**kwargs):
        kwargs['timeout']=self._remaining(kwargs.get('timeout',45))
        result=self.runner(args,**kwargs)
        self._remaining()
        return result

    def _await_readiness(self,req,runtime,editor_image=None):
        """HTTPと用途別HMACのUDS応答を確認する。収集・許可発行・台帳消費は行わない。"""
        if not self.collector_image or not self.readiness_client_container:
            raise ProviderUnavailable('Authenticated collector readiness is not configured')
        ws=str(UUID(req['workspace_id']));uid=self._member_uid(req['member_id'])
        names=[self._container_name(ws),self._collector_container_name(ws)]
        while True:
            self._remaining()
            inspected=self._run_docker(['inspect',*names],check=False)
            if inspected.returncode==0:
                rows=json.loads(inspected.stdout)
                if len(rows)!=2:raise ProviderUnavailable('Runtime identity mismatch')
                for row,name,image in zip(rows,names,(editor_image or self.editor_image,self.collector_image)):
                    if (row.get('Name')!='/'+name or row.get('Config',{}).get('Image')!=image
                            or row['Config'].get('User')!=f'{uid}:{uid}'
                            or row['Config'].get('Labels',{}).get('team.provisioning.binding')!=self._binding(req)
                            or row.get('HostConfig',{}).get('ReadonlyRootfs') is not True):
                        raise ProviderUnavailable('Runtime identity mismatch')
                if all(row.get('State',{}).get('Running') is True for row in rows):
                    if self._editor_ready(runtime.container_name) and self._collector_ready(req):return
            time.sleep(min(.25,self._remaining(.25)))

    def require_readiness_configuration(self):
        if (not self.collector_image or self.collector_root is None
                or not getattr(self,'readiness_client_container',None)):
            raise ProviderUnavailable('Authenticated readiness configuration required before provisioning')

    def _editor_ready(self,container):
        # healthzのexpiredは利用heartbeatの不在で、認可失効やHTTP待受不能とは別。
        script="""const http=require('http');let size=0,body='';
const r=http.get('http://127.0.0.1:8080/healthz',res=>{
res.on('data',b=>{size+=b.length;if(size>4096){r.destroy();process.exitCode=2;}else body+=b;});
res.on('end',()=>{try{const h=JSON.parse(body);if(res.statusCode!==200||!['alive','expired'].includes(h.status)||!Number.isFinite(h.lastHeartbeat))process.exit(2);process.stdout.write('READY',()=>process.exit(0));}catch{process.exit(2);}});
});setTimeout(()=>{r.destroy();process.exit(2)},1200);r.setTimeout(1000,()=>r.destroy());r.on('error',()=>process.exit(2));"""
        result=self._run_command(['docker','exec',container,'/usr/lib/code-server/lib/node','-e',script],
            capture_output=True,text=True,timeout=2)
        return result.returncode==0 and result.stdout=='READY'

    def _collector_ready(self,req):
        ws,uid,_,_,_,_,config=self._collector_spec(req)
        # 既存管理backendの非root clientを使う。鍵の追加配布・新container起動はしない。
        script='''import signal,sys,time
started=time.monotonic()
def stage(name):
 print('collector-stage',name,int((time.monotonic()-started)*1000),file=sys.stderr,flush=True)
stage('imports')
import os,json,time,hashlib,sys
from uuid import uuid4
from app.submission_rpc import pack,unpack,canonical,MAX_REQUEST,MAX_RESPONSE,RPCKeys
from app.submission_uds import UnixSocketTransport
from app.workspace_bootstrap import private_bytes
from app.db.database import SessionLocal
from app.provisioning_jobs import _authorized
from app import models
from sqlalchemy import text
signal.signal(signal.SIGALRM,signal.SIG_DFL);signal.setitimer(signal.ITIMER_REAL,2)
stage('config')
request=json.load(sys.stdin);uid=request.pop('owner_uid');client=request.pop('client_uid')
endpoint=request.pop('endpoint');basis_id=request.pop('basis_id');request_id=request.pop('recovery_request', None)
cleanup=request.pop('cleanup', None)
if (os.geteuid(),os.getegid())!=(client,client):raise RuntimeError('Non-root client identity mismatch')
settings=json.loads(private_bytes(sys.argv[1],65536));templates=settings['collector_templates']
tpl=templates.get(str(request['target']['student_id'])) or templates.get('default')
if not tpl or int(tpl['owner_uid'])!=uid:raise RuntimeError('Collector client configuration mismatch')
stage('db')
with SessionLocal() as db:
 db.execute(text('SET LOCAL statement_timeout=1000'));db.execute(text('SET LOCAL lock_timeout=500'))
 row=db.get(models.WorkWorkspaceProvisioning,request['workspace_id'])
 if row is None or row.state not in ('READY','PROVISIONING') or row.basis_id!=basis_id:raise RuntimeError('No current provisioning binding')
 if request_id is not None:
  from app.provisioning_jobs import require_original_request
  require_original_request(db,row,request_id)
 stage('authorization')
 if cleanup is None:
  basis=_authorized(db,row)
 else:
  from app.team_cleanup import cleanup_readiness_basis
  basis=cleanup_readiness_basis(db,row,*cleanup)
 expected={'team_id':basis.team_id,'project_id':basis.project_id,'task_id':basis.task_id,'student_id':basis.member_id,'folder_path':basis.folder_path}
 if expected!=request['target'] or basis.source_generation!=request['generation']:raise RuntimeError('Current target mismatch')
 if row.state=='READY' and row.collector_endpoint!=endpoint:raise RuntimeError('Endpoint mismatch')
 db.rollback()
stage('sign')
keys=[private_bytes(tpl[name+'_key_file'],64) for name in ('request','response')]
RPCKeys(*keys)
now=int(time.time());request.update(version=1,operation='READINESS',nonce=str(uuid4()),issued_at=now,expires_at=now+5)
t=UnixSocketTransport(endpoint,uid,enabled=True)
frame=pack(request,keys[0],b'COLLECTOR_READINESS_REQUEST\\0',MAX_REQUEST)
stage('exchange')
reply=t.exchange(frame,timeout=1,max_response=MAX_RESPONSE+4)
stage('verify')
result=unpack(reply,keys[1],b'COLLECTOR_READINESS_RESPONSE\\0',MAX_RESPONSE)
if result!={'binding':hashlib.sha256(canonical(request)).hexdigest(),'ready':True}:raise RuntimeError('Readiness binding mismatch')
if not request['issued_at']<=int(time.time())<request['expires_at']:raise RuntimeError('Readiness expired')
print('READY',end='')
'''
        request={'workspace_id':ws,'target':config['target'],'generation':int(req['source_generation']),
                 'owner_uid':uid,'client_uid':self.collector_client_uid,'basis_id':req['basis_id'],
                 'endpoint':str(PurePosixPath(self.backend_collector_sockets_root)/ws/'socket'/'collect.sock')}
        if req.get('operation') == 'RECOVER':
            request['recovery_request'] = req['request_id']
        if req.get('operation') in ('CLEANUP_INSPECT', 'CLEANUP_APPLY'):
            request['cleanup'] = [req['operation_id'], req['request_id']]
        probe = getattr(self, 'lookup_probe', None)
        if probe is not None and req.get('operation') == 'LOOKUP':
            return probe.check(self, script, request)
        args=['docker','exec','-i',self.readiness_client_container,'python','-B','-c',script,self.readiness_client_settings]
        # Bound launch and imports separately from the two-second probe budget.
        started = time.monotonic()
        try:
            result = self._run_command(args, input=json.dumps(request),
                                       capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired as error:
            self._log_collector_probe_failure(error.stderr, 'timeout', started)
            return False
        if result.returncode == 0 and result.stdout == 'READY':
            return True
        self._log_collector_probe_failure(result.stderr, result.returncode, started)
        return False

    @staticmethod
    def _log_collector_probe_failure(stderr, status, started):
        if isinstance(stderr, bytes):
            stderr = stderr.decode('ascii', errors='replace')
        stages = re.findall(
            r'^collector-stage (imports|config|db|authorization|sign|exchange|verify) ([0-9]{1,8})$',
            stderr or '', re.MULTILINE)
        stage, elapsed = stages[-1] if stages else ('launch', '-')
        logging.getLogger(__name__).warning(
            'Collector readiness failed: stage=%s elapsed_ms=%s total_ms=%d status=%s',
            stage, elapsed, int((time.monotonic() - started) * 1000), status)

    def _ensure_dir_private(self, path, uid):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)
        if hasattr(os, 'chown') and os.geteuid() == 0:
            os.chown(path, uid, uid)

    def _write_routes_and_reload(self, updates, *, expected=None, activation=None):
        routes = {}
        if self.routes_file.exists():
            try:
                loaded = json.loads(self.routes_file.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    routes.update(loaded)
            except Exception:
                if expected is not None:
                    raise ProviderUnavailable('Unable to verify current gateway routes') from None
                pass
        if expected is not None and routes != expected:
            raise ProviderUnavailable('Gateway routes changed')
        for k, v in self.static_routes.items():
            routes.setdefault(k, v)
        for ws_id, val in updates.items():
            if val is None:
                routes.pop(ws_id, None)
            else:
                routes[ws_id] = val
        self.routes_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_routes = self.routes_file.with_suffix('.tmp')
        fd = os.open(tmp_routes, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(routes, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_routes, self.routes_file)

        if activation is None:
            self._apply_gateway_routes(routes)
        else:
            self._apply_gateway_routes(routes, activation=activation)

    def _apply_gateway_routes(self, routes, *, activation=None):
        # nginx.conf再生成（動的ルート群）
        tpl = self.nginx_template.read_text(encoding='utf-8')
        from render_gateway import render_dynamic
        pairs = []
        for ws_id, ws_url in sorted(routes.items()):
            upstream = ws_url.split('://', 1)[1] if '://' in ws_url else ws_url
            pairs.append((ws_id, upstream))
        conf = render_dynamic(tpl, pairs)
        if self.index_html != '/index.html':
            conf = conf.replace('/index.html', self.index_html).replace(
                'root /srv/web;', f'root /srv/web;\n    index {self.index_html.lstrip("/")};'
            )
        if activation:
            # Only a worker using this generation can return this nonce over the private probe.
            marker = '  upstream backend_upstream {'
            if conf.count(marker) != 1:
                raise ProviderUnavailable('Gateway probe marker unavailable')
            probe = ('  server { listen unix:/tmp/provision-reload.sock; '
                     f'location = /generation {{ return 200 "{activation}"; }} }}\n')
            conf = conf.replace(marker, probe + marker)
        tmp_conf = self.nginx_conf_out.with_suffix('.tmp')
        fd = os.open(tmp_conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(conf)
            stream.flush()
            os.fsync(stream.fileno())
        if activation:
            self._run_docker(['exec', self.gateway_container, 'nginx', '-t', '-c', str(tmp_conf)])
        os.replace(tmp_conf, self.nginx_conf_out)

        if self.gateway_container:
            # gateway起動時と同じ管理設定を検査し、既定設定への取り違えを防ぐ。
            self._run_docker(['exec', self.gateway_container, 'nginx', '-t', '-c', str(self.nginx_conf_out)])
            self._run_docker(['kill', '-s', 'HUP', self.gateway_container])

    def _confirm_gateway(self, routes):
        if not self.gateway_container:
            raise ProviderUnavailable('Managed gateway required')
        activation = secrets.token_hex(24)
        self._apply_gateway_routes(routes, activation=activation)
        while True:
            self._remaining()
            reply = self._run_docker(['exec', self.gateway_container, 'curl', '--silent',
                '--fail', '--max-time', '1', '--noproxy', '*', '--unix-socket',
                '/tmp/provision-reload.sock', 'http://localhost/generation'], check=False)
            if reply.returncode == 0 and reply.stdout == activation:
                return
            time.sleep(self._remaining(.1))

    def _editor_config_body(self):
        if self.editor_auth_mode == 'none':
            return 'bind-addr: 0.0.0.0:8080\nauth: none\ncert: false\ndisable-telemetry: true\ndisable-update-check: true\n'
        pw = secrets.token_urlsafe(32)
        return f'bind-addr: 0.0.0.0:8080\nauth: password\npassword: {pw}\ncert: false\ndisable-telemetry: true\ndisable-update-check: true\n'

    @staticmethod
    def _personal_config(phc):
        return ('bind-addr: 0.0.0.0:8080\nauth: password\nhashed-password: '
                + phc + '\ncert: false\ndisable-telemetry: true\ndisable-update-check: true\n')

    def _activate_new_password(self, req):
        from app.provisioner_rpc import validate_personal
        credential = req['editor_password']
        validate_personal(credential, provision=True)
        cfg = self._personal_config(credential['phc'])
        ws = str(UUID(req['workspace_id']))
        uid = self._member_uid(req['member_id'])
        script = """import os,sys
os.umask(0o077)
os.chdir('/target')
with open('personal-config.tmp','xb') as f:
 f.write(sys.stdin.buffer.read(1024)); f.flush(); os.fsync(f.fileno())
os.replace('personal-config.tmp','config.yaml')
with open('personal-ready','xb') as f: os.fsync(f.fileno())
fd=os.open('.',os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)"""
        result=self._run_command(['docker','run','--rm','-i','--network','none','--read-only',
            '--memory','48m','--memory-swap','48m',
            '--pull','never','--cap-drop','ALL','--security-opt','no-new-privileges:true','--user',f'{uid}:{uid}',
            '-v',f'{self.host_runtime_root/ws/"editor-config"}:/target:rw','--entrypoint','python',
            PasswordNetwork(self).pins()['probe_image'],'-IB','-c',script],
            input=cfg, capture_output=True,text=True,timeout=8)
        if result.returncode:
            raise ProviderUnavailable('Credential activation failed')

    def _prepare_rootless_editor_dir(self, ws, uid, cfg_body, host_ws_root):
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        host_rt = self.host_runtime_root
        script = (
            f'test -d "/ws_root/w-{ws}" && test ! -L "/ws_root/w-{ws}" || exit 2; '
            f'mkdir -p "/rt/{ws}/editor-data" "/rt/{ws}/editor-config" && '
            f'if [ ! -f "/rt/{ws}/editor-config/config.yaml" ]; then cat > "/rt/{ws}/editor-config/config.yaml"; else cat >/dev/null; fi && '
            f'chown -R {uid}:{uid} "/rt/{ws}" && '
            f'chmod 700 "/rt/{ws}" "/rt/{ws}/editor-data" "/rt/{ws}/editor-config" && '
            f'chmod 600 "/rt/{ws}/editor-config/config.yaml"'
        )
        cfg_res = self._run_command(
            ['docker', 'run', '--rm', '-i', '--cap-drop', 'ALL', '--cap-add', 'CHOWN',
             '--cap-add', 'FOWNER', '--cap-add', 'DAC_OVERRIDE', '--user', '0:0',
             '-v', f'{host_ws_root}:/ws_root:ro',
             '-v', f'{host_rt}:/rt:rw', '--entrypoint', '/bin/sh',
             self.rootless_helper_image, '-c', script],
            input=cfg_body, capture_output=True, text=True, timeout=30,
        )
        if cfg_res.returncode != 0:
            raise ProviderUnavailable('Workspace directory or runtime config unavailable')

    def _collector_spec(self, req):
        ws = str(UUID(req['workspace_id']))
        uid = self._member_uid(req['member_id'])
        col_name = self._collector_container_name(ws)
        task_id = int(req['task_id'])
        folder_path = self.task_folders.get(task_id)
        if not folder_path and self.settings.get('default_task_folder_template'):
            folder_path = str(self.settings['default_task_folder_template']).format(task_id=task_id)
        if not folder_path:
            raise ProviderUnavailable('Unknown task folder for collector')
        member_keys_host = self.collector_keys_by_member.get(int(req['member_id'])) or self.settings.get('default_collector_keys_dir')
        if not member_keys_host:
            raise ProviderUnavailable('Missing collector keys for member')
        _, host_ws_root = self._member_workspaces_roots(req['member_id'])
        host_ws_dir = host_ws_root / ('w-' + ws)
        host_col_base = self.host_collector_root
        col_settings = {
            'authorization_key_file': '/run/collector-keys/authorization.key',
            'request_key_file': '/run/collector-keys/request.key',
            'response_key_file': '/run/collector-keys/response.key',
            'client_gid': self.collector_client_uid,
            'client_uid': self.collector_client_uid,
            'collector_id': f'auto-col-{ws[:12]}',
            'endpoint': '/run/collector/collect.sock',
            'generation': int(req['source_generation']),
            'owner_uid': uid,
            'root': '/source',
            'server_ledger': '/run/collector-ledger/requests.sqlite',
            'workspace_id': ws,
            'target': {
                'folder_path': folder_path,
                'project_id': int(req['project_id']),
                'student_id': int(req['member_id']),
                'task_id': task_id,
                'team_id': int(req['team_id']),
            },
        }
        return ws, uid, col_name, member_keys_host, host_ws_dir, host_col_base, col_settings

    def _collector_setup_script(self, ws, uid):
        return '\n'.join([
            'import os, sqlite3, sys',
            'from pathlib import Path',
            f'base = Path("/col/{ws}")',
            'for sub, mode in (("socket", 0o770), ("config", 0o700), ("ledger", 0o700)):',
            '    d = base / sub',
            '    d.mkdir(parents=True, exist_ok=True)',
            '    os.chmod(d, mode)',
            f'    os.chown(d, {uid}, {uid})',
            'base.chmod(0o711)',
            f'os.chown(base, {uid}, {uid})',
            'lp = base / "ledger" / "requests.sqlite"',
            'if not lp.exists():',
            '    fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)',
            '    os.close(fd)',
            '    conn = sqlite3.connect(lp)',
            '    conn.execute("PRAGMA synchronous=FULL")',
            '    conn.executescript("CREATE TABLE meta(version INTEGER NOT NULL CHECK(version=1)); INSERT INTO meta VALUES(1); CREATE TABLE requests(submission_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN (\'ACCEPTED\',\'COMPLETE\',\'UNKNOWN\')));")',
            '    conn.close()',
            f'os.chown(lp, {uid}, {uid})',
            'os.chmod(lp, 0o600)',
            'sp = base / "config" / "settings.json"',
            'fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)',
            'os.write(fd, sys.stdin.read().encode())',
            'os.close(fd)',
            f'os.chown(sp, {uid}, {uid})',
            'os.chmod(sp, 0o600)',
        ])

    def _prepare_rootless_both_dirs(self, ws, uid, cfg_body, host_ws_root, col_settings):
        """editor用とcollector用のrootlessディレクトリ初期化を1回のhelperコンテナでまとめて行う。"""
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self.collector_root.mkdir(parents=True, exist_ok=True)
        host_rt = self.host_runtime_root
        host_col_base = self.host_collector_root
        payload = json.dumps({'editor_cfg': cfg_body, 'col_settings': json.dumps(col_settings, sort_keys=True)})
        script = '\n'.join([
            'import json, os, sqlite3, sys',
            'from pathlib import Path',
            'data = json.load(sys.stdin)',
            f'ws_dir = Path("/ws_root/w-{ws}")',
            'if not ws_dir.is_dir() or ws_dir.is_symlink(): sys.exit(2)',
            f'rt = Path("/rt/{ws}")',
            'for sub in ("editor-data", "editor-config"):',
            '    (rt / sub).mkdir(parents=True, exist_ok=True)',
            'cfg_path = rt / "editor-config" / "config.yaml"',
            'if not cfg_path.exists(): cfg_path.write_text(data["editor_cfg"], encoding="utf-8")',
            'for root_p, dirs, files in os.walk(rt):',
            f'    os.chown(root_p, {uid}, {uid})',
            '    for f in files: os.chown(os.path.join(root_p, f), ' + str(uid) + ', ' + str(uid) + ')',
            'os.chmod(rt, 0o700)',
            'os.chmod(rt / "editor-data", 0o700)',
            'os.chmod(rt / "editor-config", 0o700)',
            'os.chmod(cfg_path, 0o600)',
            f'base = Path("/col/{ws}")',
            'for sub, mode in (("socket", 0o770), ("config", 0o700), ("ledger", 0o700)):',
            '    d = base / sub',
            '    d.mkdir(parents=True, exist_ok=True)',
            '    os.chmod(d, mode)',
            f'    os.chown(d, {uid}, {uid})',
            'base.chmod(0o711)',
            f'os.chown(base, {uid}, {uid})',
            'lp = base / "ledger" / "requests.sqlite"',
            'if not lp.exists():',
            '    fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)',
            '    os.close(fd)',
            '    conn = sqlite3.connect(lp)',
            '    conn.execute("PRAGMA synchronous=FULL")',
            '    conn.executescript("CREATE TABLE meta(version INTEGER NOT NULL CHECK(version=1)); INSERT INTO meta VALUES(1); CREATE TABLE requests(submission_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN (\'ACCEPTED\',\'COMPLETE\',\'UNKNOWN\')));")',
            '    conn.close()',
            f'os.chown(lp, {uid}, {uid})',
            'os.chmod(lp, 0o600)',
            'sp = base / "config" / "settings.json"',
            'fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)',
            'os.write(fd, data["col_settings"].encode())',
            'os.close(fd)',
            f'os.chown(sp, {uid}, {uid})',
            'os.chmod(sp, 0o600)',
        ])
        res = self._run_command(
            ['docker', 'run', '--rm', '-i', '--cap-drop', 'ALL', '--cap-add', 'CHOWN',
             '--memory', '64m', '--memory-swap', '64m',
             '--cap-add', 'FOWNER', '--cap-add', 'DAC_OVERRIDE', '--user', '0:0',
             '-v', f'{host_ws_root}:/ws_root:ro',
             '-v', f'{host_rt}:/rt:rw',
             '-v', f'{host_col_base}:/col:rw',
             self.rootless_helper_image, 'python', '-B', '-c', script],
            input=payload, capture_output=True, text=True, timeout=45,
        )
        if res.returncode != 0:
            raise ProviderUnavailable('Workspace directory or runtime config unavailable')

    def _provision_collector(self, req, *, skip_setup=False):
        self.collector_root.mkdir(parents=True, exist_ok=True)
        ws, uid, col_name, member_keys_host, host_ws_dir, host_col_base, col_settings = self._collector_spec(req)
        if not skip_setup:
            inspect_col = self._run_docker(['inspect', '-f', '{{.State.Running}}', col_name], check=False)
            if inspect_col.returncode == 0:
                if inspect_col.stdout.strip() != 'true':
                    self._run_docker(['start', col_name])
                return validate_internal_socket_path(
                    str(PurePosixPath(self.backend_collector_sockets_root) / ws / 'socket' / 'collect.sock')
                )
            setup_py = self._collector_setup_script(ws, uid)
            res = self._run_command(
                ['docker', 'run', '--rm', '-i', '--cap-drop', 'ALL', '--cap-add', 'CHOWN',
                 '--cap-add', 'FOWNER', '--cap-add', 'DAC_OVERRIDE', '--user', '0:0',
                 '-v', f'{host_col_base}:/col:rw',
                 self.collector_image, 'python', '-B', '-c', setup_py],
                input=json.dumps(col_settings, sort_keys=True), capture_output=True, text=True, timeout=30,
            )
            if res.returncode != 0:
                raise ProviderUnavailable('Collector initialization failed')
        self._run_docker(self._collector_run_args(req))
        return validate_internal_socket_path(
            str(PurePosixPath(self.backend_collector_sockets_root) / ws / 'socket' / 'collect.sock')
        )

    def _collector_run_args(self, req):
        ws, uid, col_name, member_keys_host, host_ws_dir, host_col_base, _ = self._collector_spec(req)
        args=[
            'run', '-d', '--name', col_name,
            '--label', 'team.provisioning.binding='+self._binding(req),
            '--user', f'{uid}:{uid}', '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges:true',
            '--cpus', '0.25', '--memory', '192m', '--memory-swap', '384m', '--pids-limit', '32',
            '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=16m',
            '--network', 'none',
            '-v', f'{host_ws_dir}:/source:ro',
            '-v', f'{host_col_base}/{ws}/socket:/run/collector:rw',
            '-v', f'{host_col_base}/{ws}/config:/run/collector-config:ro',
            '-v', f'{member_keys_host}:/run/collector-keys:ro',
            '-v', f'{host_col_base}/{ws}/ledger:/run/collector-ledger:rw',
        ]
        if self.host_collector_app_root:
            args.extend(['-v',f'{self.host_collector_app_root}:/app/app:ro'])
        args.extend([self.collector_image, 'python', '-B', '-m', 'app.snapshot_runtime',
            '--approved-synthetic', '--settings', '/run/collector-config/settings.json',
        ])
        return args

    def build_docker_run_args(self, req, *, skip_prepare=False):
        ws = str(UUID(req['workspace_id']))
        uid = self._member_uid(req['member_id'])
        container = self._container_name(ws)
        alias = self._request_alias(req)
        ws_root, host_ws_root = self._member_workspaces_roots(req['member_id'])
        host_ws_dir = host_ws_root / ('w-' + ws)
        rt_dir = self.runtime_root / ws
        host_rt_dir = self.host_runtime_root / ws
        ed_data = rt_dir / 'editor-data'
        ed_cfg = rt_dir / 'editor-config'
        if not skip_prepare:
            cfg_body = self._editor_config_body()
            if self.rootless_helper_image and self.runner is subprocess.run:
                self._prepare_rootless_editor_dir(ws, uid, cfg_body, host_ws_root)
            else:
                ws_dir = ws_root / ('w-' + ws)
                if not ws_dir.is_dir() or ws_dir.is_symlink():
                    raise ProviderUnavailable('Workspace directory unavailable')
                self._ensure_dir_private(rt_dir, uid)
                self._ensure_dir_private(ed_data, uid)
                self._ensure_dir_private(ed_cfg, uid)
                cfg_file = ed_cfg / 'config.yaml'
                if not cfg_file.exists():
                    fd = os.open(cfg_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                        stream.write(cfg_body)
                        stream.flush()
                        os.fsync(stream.fileno())
                    if hasattr(os, 'chown') and os.geteuid() == 0:
                        os.chown(cfg_file, uid, uid)
        args = [
            'run', '-d',
            '--name', container,
            '--label', 'team.provisioning.binding='+self._binding(req),
            '--user', f'{uid}:{uid}',
            '--network', network_name(self.prefix, ws) if 'editor_password' in req else self.network,
            '--network-alias', alias,
            '--read-only',
            '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges:true',
            '--pull', 'never',
            '--pids-limit', '256',
            '--memory', '2048m',
            '--cpus', '2.0',
            '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=64m',
            '-e', 'HOME=/editor-data',
            '-e', 'NODE_COMPILE_CACHE=/tmp/nc',
            '-e', 'USER=coder',
            '-v', f'{host_ws_dir}:/workspace:rw,rprivate',
            '-v', f'{host_rt_dir}/editor-data:/editor-data:rw',
            '-v', f'{host_rt_dir}/editor-config:/run/editor-config:ro',
        ]
        if self.host_tools_root is not None:
            args.extend(['-v', f'{self.host_tools_root}:/run/managed:ro', '--entrypoint', '/bin/sh',
                         self.editor_image])
            if 'editor_password' in req:
                args.extend(['-ec', '"/usr/lib/code-server/lib/node" -e "$1" "$2"; shift 2; exec /bin/sh /run/managed/launch_code_server.sh "$@"',
                             'editor-password-stage', STAGE, ws])
            else:
                args.append('/run/managed/launch_code_server.sh')
        else:
            args.append(self.editor_image)
        args.extend([
            '--config', '/run/editor-config/config.yaml',
            '--bind-addr', '0.0.0.0:8080',
            '--user-data-dir', '/editor-data',
            '--extensions-dir', '/opt/team-extensions',
            '/workspace',
        ])
        if 'editor_password' in req:
            args.insert(args.index('/workspace'), '--disable-proxy')
        return args

    @bounded_runtime(PROVISIONING_BUDGET_SECONDS,rpc_seconds=PROVISIONING_RPC_SECONDS)
    def provision(self, req):
        self._guard_cleanup(req)
        self._guard_editor_availability(req)
        self.require_readiness_configuration()
        ws = str(UUID(req['workspace_id']))
        container = self._container_name(ws)
        alias = self._request_alias(req)
        ws_upstream = validate_internal_upstream(f'ws://{alias}:8080', allowed_schemes=('ws',))
        has_collector = bool(self.collector_image and self.collector_root is not None)
        personal = 'editor_password' in req
        if personal:
            if (not self.supports_personal_password() or not has_collector
                    or os.path.lexists(self.runtime_root/ws) or os.path.lexists(self.collector_root/ws)):
                raise ProviderUnavailable('Isolated fresh workspace required')
            # 名前競合があればDocker runが拒否する。既存コンテナを再起動・再利用しない。
            PasswordNetwork(self).create(req)
        if has_collector and self.rootless_helper_image and (personal or self.runner is subprocess.run):
            col_name = self._collector_container_name(ws)
            if not (self.runtime_root / ws).exists() and not (self.collector_root / ws).exists():
                editor_exists = False
                col_exists = False
                editor_running = False
                col_running = False
            else:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    ed_fut = pool.submit(copy_context().run,self._run_docker, ['inspect', '-f', '{{.State.Running}}', container], check=False)
                    col_fut = pool.submit(copy_context().run,self._run_docker, ['inspect', '-f', '{{.State.Running}}', col_name], check=False)
                    inspect_res = ed_fut.result()
                    inspect_col = col_fut.result()
                editor_exists = inspect_res.returncode == 0
                col_exists = inspect_col.returncode == 0
                editor_running = editor_exists and inspect_res.stdout.strip() == 'true'
                col_running = col_exists and inspect_col.stdout.strip() == 'true'
            both_missing = (not editor_exists) and (not col_exists)
            if personal and not both_missing:
                raise ProviderUnavailable('Personal credentials require a new Editor')
            if both_missing:
                uid = self._member_uid(req['member_id'])
                _, host_ws_root = self._member_workspaces_roots(req['member_id'])
                _, _, _, _, _, _, col_settings = self._collector_spec(req)
                self._prepare_rootless_both_dirs(ws, uid, '' if personal else self._editor_config_body(), host_ws_root, col_settings)

            def _ensure_editor():
                if editor_exists:
                    if not editor_running:
                        self._run_docker(['start', container])
                else:
                    self._run_docker(self.build_docker_run_args(req, skip_prepare=both_missing))

            def _ensure_collector():
                if col_exists:
                    if not col_running:
                        self._run_docker(['start', col_name])
                    return validate_internal_socket_path(
                        str(PurePosixPath(self.backend_collector_sockets_root) / ws / 'socket' / 'collect.sock')
                    )
                return self._provision_collector(req, skip_setup=both_missing)

            with ThreadPoolExecutor(max_workers=2) as pool:
                ed_run = pool.submit(copy_context().run,_ensure_editor)
                col_run = pool.submit(copy_context().run,_ensure_collector)
                ed_run.result()
                collector_ep = col_run.result()
        else:
            inspect_res = self._run_docker(['inspect', '-f', '{{.State.Running}}', container], check=False)
            if inspect_res.returncode == 0:
                if inspect_res.stdout.strip() != 'true':
                    self._run_docker(['start', container])
            else:
                args = self.build_docker_run_args(req)
                self._run_docker(args)
            if has_collector:
                collector_ep = self._provision_collector(req)
            else:
                collector_ep = validate_internal_socket_path(
                    str(PurePosixPath(self.settings.get('collector_endpoint_dir', '/run/collector-a')) / 'collect.sock')
                )
        runtime=ProvisionedRuntime(
            editor_upstream=ws_upstream,
            collector_endpoint=collector_ep,
            container_name=container,
        )
        if personal:
            self._check_recovery_containers(req)
            expected = PasswordNetwork(self).measure(req)
            self._activate_new_password(req)
        self._await_readiness(req,runtime)
        if personal and PasswordNetwork(self).topology(req) != expected:
            raise ProviderUnavailable('Editor isolation changed')
        self._remaining()
        self._write_routes_and_reload({ws: ws_upstream})
        self._remaining()
        self._await_readiness(req,runtime)
        self._publish_receipt(req,runtime)
        return runtime

    @bounded_runtime(8,rpc_seconds=10)
    def verify_alive(self, req):
        container = self._container_name(req['workspace_id'])
        res = self._run_docker(['inspect', '-f', '{{.State.Running}}', container], check=False)
        if res.returncode != 0 or res.stdout.strip() != 'true':
            return False
        if self.collector_image and self.collector_root is not None:
            col = self._collector_container_name(req['workspace_id'])
            cres = self._run_docker(['inspect', '-f', '{{.State.Running}}', col], check=False)
            return cres.returncode == 0 and cres.stdout.strip() == 'true'
        return True

    @bounded_runtime(PROVISIONING_BUDGET_SECONDS, rpc_seconds=PROVISIONING_RPC_SECONDS)
    def team_cleanup(self, req):
        from app.team_cleanup_runtime import cleanup
        return cleanup(self, req)

    def _guard_cleanup(self, req):
        if os.path.lexists(self.routes_file.parent / 'team-cleanups' / (str(UUID(req['workspace_id'])) + '.json')):
            raise ProviderUnavailable('Workspace cleanup has claimed this workspace')

    def _guard_editor_availability(self, req):
        from app.editor_availability_runtime import require_open
        require_open(self, req)

    @bounded_runtime(20,rpc_seconds=PROVISIONING_RPC_SECONDS)
    def change_editor_availability(self, req):
        from app.editor_availability_runtime import from_rpc
        return from_rpc(self, req)

    @bounded_runtime(8,rpc_seconds=10)
    def retire(self, req):
        self._guard_cleanup(req)
        self._guard_editor_availability(req)
        ws = str(UUID(req['workspace_id']))
        container = self._container_name(ws)
        self._run_docker(['stop', '--time', '5', container], check=False)
        if self.collector_image and self.collector_root is not None:
            self._run_docker(['stop', '--time', '5', self._collector_container_name(ws)], check=False)
        self._write_routes_and_reload({ws: None})


def configured_provisioner_server(settings, *, enabled=False):
    if enabled is not True or sys.platform != 'linux':
        reject()
    from app.submission_server import UDSServer
    keys, auth_key = _keys_from(settings)
    executor = DockerRuntimeExecutor(settings)
    executor.require_readiness_configuration()
    handler = ProvisionerRPCServer(keys, ProvisionerAuthorizationVerifier(auth_key), executor)
    return UDSServer(
        settings['endpoint'],
        handler,
        int(settings['client_uid']),
        int(settings['client_gid']),
        enabled=True,
        timeout=PROVISIONING_SERVER_SECONDS,
        max_timeout=PROVISIONING_RPC_SECONDS,
        max_request=64 * 1024,
    )


def serve_provisioner(server):
    stopped = False

    def request_stop(*_):
        nonlocal stopped
        stopped = True

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, request_stop)
    try:
        server.serve(lambda: stopped, interruptible_accept=True)
    finally:
        executor = getattr(getattr(server, 'handler', None), 'executor', None)
        probe = getattr(executor, 'lookup_probe', None)
        if probe is not None:
            probe.close()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--settings', required=True)
    parser.add_argument('--approved-isolated', action='store_true')
    args = parser.parse_args()
    if not args.approved_isolated:
        reject()
    settings = json.loads(private_bytes(args.settings, 65536))
    server = configured_provisioner_server(settings, enabled=True)
    serve_provisioner(server)
