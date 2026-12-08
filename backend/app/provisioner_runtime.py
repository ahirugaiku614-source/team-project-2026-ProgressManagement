"""Phase 2: Linuxホスト/管理ワーカー用の実コンテナ配備ランタイムとUDS RPCサーバー。

WebバックエンドにはDockerソケットを公開せず、本モジュールのみが固定設定JSONと
署名付きUDS RPC（SO_PEERCRED + HMAC）を通じて許可されたコンテナ操作を実行する。
"""
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import signal
import subprocess
import sys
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
from app.submission_ledger import private_storage
from app.submission_provider import ProviderUnavailable
from app.submission_rpc import RPCKeys, reject
from app.workspace_bootstrap import private_bytes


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
        max_timeout=45,
    )
    return RemoteProvisionerDriver(keys, transport, auth_key)


class DockerRuntimeExecutor:
    """固定イメージ・固定ネットワーク・固定リソース制限で実code-serverコンテナを配備する。"""

    def __init__(self, settings, *, runner=subprocess.run):
        self.settings = dict(settings)
        self.runner = runner
        self.prefix = validate_container_name(settings.get('container_prefix', 'phase1-auto'))
        self.network = validate_container_name(settings['docker_network'])
        self.editor_image = str(settings['editor_image'])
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

    def _member_uid(self, member_id):
        default_uid = int(self.settings.get('default_member_uid', 2000 + int(member_id)))
        uid = self.member_uids.get(int(member_id), default_uid)
        if uid <= 0 or uid > 65535:
            raise ProviderUnavailable('Invalid non-root member UID')
        return uid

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

    def _run_docker(self, args, *, check=True):
        res = self.runner(['docker', *args], capture_output=True, text=True, timeout=30)
        if check and res.returncode != 0:
            raise ProviderUnavailable('Container runtime command failed')
        return res

    def _ensure_dir_private(self, path, uid):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)
        if hasattr(os, 'chown') and os.geteuid() == 0:
            os.chown(path, uid, uid)

    def _write_routes_and_reload(self, updates):
        routes = {}
        if self.routes_file.exists():
            try:
                loaded = json.loads(self.routes_file.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    routes.update(loaded)
            except Exception:
                pass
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
        tmp_conf = self.nginx_conf_out.with_suffix('.tmp')
        fd = os.open(tmp_conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(conf)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_conf, self.nginx_conf_out)

        if self.gateway_container:
            self._run_docker(['exec', self.gateway_container, 'nginx', '-t'])
            self._run_docker(['kill', '-s', 'HUP', self.gateway_container])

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
        cfg_res = self.runner(
            ['docker', 'run', '--rm', '-i', '--cap-drop', 'ALL', '--cap-add', 'CHOWN',
             '--cap-add', 'FOWNER', '--cap-add', 'DAC_OVERRIDE', '--user', '0:0',
             '-v', f'{host_ws_root}:/ws_root:ro',
             '-v', f'{host_rt}:/rt:rw', '--entrypoint', '/bin/sh',
             self.rootless_helper_image, '-c', script],
            input=cfg_body, capture_output=True, text=True, timeout=30,
        )
        if cfg_res.returncode != 0:
            raise ProviderUnavailable('Workspace directory or runtime config unavailable')

    def _provision_collector(self, req):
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
        self.collector_root.mkdir(parents=True, exist_ok=True)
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
        inspect_col = self._run_docker(['inspect', '-f', '{{.State.Running}}', col_name], check=False)
        if inspect_col.returncode == 0:
            if inspect_col.stdout.strip() != 'true':
                self._run_docker(['start', col_name])
            return validate_internal_socket_path(
                str(PurePosixPath(self.backend_collector_sockets_root) / ws / 'socket' / 'collect.sock')
            )
        setup_py = '\n'.join([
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
        res = self.runner(
            ['docker', 'run', '--rm', '-i', '--cap-drop', 'ALL', '--cap-add', 'CHOWN',
             '--cap-add', 'FOWNER', '--cap-add', 'DAC_OVERRIDE', '--user', '0:0',
             '-v', f'{host_col_base}:/col:rw',
             self.collector_image, 'python', '-B', '-c', setup_py],
            input=json.dumps(col_settings, sort_keys=True), capture_output=True, text=True, timeout=30,
        )
        if res.returncode != 0:
            raise ProviderUnavailable('Collector initialization failed')
        self._run_docker([
            'run', '-d', '--name', col_name,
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
            self.collector_image, 'python', '-B', '-m', 'app.snapshot_runtime',
            '--approved-synthetic', '--settings', '/run/collector-config/settings.json',
        ])
        return validate_internal_socket_path(
            str(PurePosixPath(self.backend_collector_sockets_root) / ws / 'socket' / 'collect.sock')
        )

    def build_docker_run_args(self, req):
        ws = str(UUID(req['workspace_id']))
        uid = self._member_uid(req['member_id'])
        container = self._container_name(ws)
        alias = self._alias_name(ws)
        ws_root, host_ws_root = self._member_workspaces_roots(req['member_id'])
        host_ws_dir = host_ws_root / ('w-' + ws)
        rt_dir = self.runtime_root / ws
        host_rt_dir = self.host_runtime_root / ws
        ed_data = rt_dir / 'editor-data'
        ed_cfg = rt_dir / 'editor-config'
        if self.editor_auth_mode == 'none':
            cfg_body = 'bind-addr: 0.0.0.0:8080\nauth: none\ncert: false\ndisable-telemetry: true\ndisable-update-check: true\n'
        else:
            pw = secrets.token_urlsafe(32)
            cfg_body = f'bind-addr: 0.0.0.0:8080\nauth: password\npassword: {pw}\ncert: false\ndisable-telemetry: true\ndisable-update-check: true\n'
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
            '--user', f'{uid}:{uid}',
            '--network', self.network,
            '--network-alias', alias,
            '--read-only',
            '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges:true',
            '--pids-limit', '128',
            '--memory', '1536m',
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
                         self.editor_image, '/run/managed/launch_code_server.sh'])
        else:
            args.append(self.editor_image)
        args.extend([
            '--config', '/run/editor-config/config.yaml',
            '--bind-addr', '0.0.0.0:8080',
            '--user-data-dir', '/editor-data',
            '--extensions-dir', '/opt/team-extensions',
            '/workspace',
        ])
        return args

    def provision(self, req):
        ws = str(UUID(req['workspace_id']))
        container = self._container_name(ws)
        alias = self._alias_name(ws)
        inspect_res = self._run_docker(['inspect', '-f', '{{.State.Running}}', container], check=False)
        if inspect_res.returncode == 0:
            if inspect_res.stdout.strip() != 'true':
                self._run_docker(['start', container])
        else:
            args = self.build_docker_run_args(req)
            self._run_docker(args)
        ws_upstream = validate_internal_upstream(f'ws://{alias}:8080', allowed_schemes=('ws',))
        if self.collector_image and self.collector_root is not None:
            collector_ep = self._provision_collector(req)
        else:
            collector_ep = validate_internal_socket_path(
                str(PurePosixPath(self.settings.get('collector_endpoint_dir', '/run/collector-a')) / 'collect.sock')
            )
        self._write_routes_and_reload({ws: ws_upstream})
        return ProvisionedRuntime(
            editor_upstream=ws_upstream,
            collector_endpoint=collector_ep,
            container_name=container,
        )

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

    def retire(self, req):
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
    handler = ProvisionerRPCServer(keys, ProvisionerAuthorizationVerifier(auth_key), executor)
    return UDSServer(
        settings['endpoint'],
        handler,
        int(settings['client_uid']),
        int(settings['client_gid']),
        enabled=True,
        timeout=35,
        max_timeout=45,
        max_request=64 * 1024,
    )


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
    stopped = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopped.append(True))
    server.serve(lambda: bool(stopped))
