"""個人パスワードを投入する前の専用bridge・実TCP検査。既存bridgeは流用しない。"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from ipaddress import IPv4Address
import hashlib
import json
import re
import time
from uuid import UUID

from app.submission_provider import ProviderUnavailable


def denied():
    raise ProviderUnavailable('Editor ingress isolation could not be confirmed')


def network_name(prefix, workspace):
    return f'{prefix}-private-{UUID(workspace).hex}'


# この段階は認証情報もworkspaceのコードも読み込まない。管理側のRO設定mount
# に新規発行された起動マーカーが現れるまで、固定の疎通応答だけを返す。
STAGE = """const fs=require('fs'), http=require('http');
const server=http.createServer((req,res)=>{res.writeHead(req.url==='/isolation-check'?200:404);
res.end(req.url==='/isolation-check'?process.argv[1]:'');});
server.listen(8080,'0.0.0.0');
const timer=setInterval(()=>{if(fs.existsSync('/run/editor-config/personal-ready')){
clearInterval(timer);server.close();server.closeAllConnections();}},100);"""


PROBE = r"""import errno,http.client,socket,sys
path,host,mode,workspace,alias=sys.argv[1:]
if mode=='allow' and {r[4][0] for r in socket.getaddrinfo(alias,8080,type=socket.SOCK_STREAM)}!={host}:
 sys.exit(2)
with socket.socket() as s:
 s.settimeout(1.5)
 try: s.connect((host,8080))
 except OSError as e:
  sys.exit(0 if mode=='deny' and (isinstance(e,TimeoutError) or e.errno in
   (errno.ECONNREFUSED,errno.EHOSTUNREACH,errno.ENETUNREACH,errno.ETIMEDOUT)) else 2)
 if mode=='deny': sys.exit(2)
 s.sendall(('GET '+path+' HTTP/1.0\r\nHost: fixture\r\n\r\n').encode())
 r=http.client.HTTPResponse(s);r.begin()
 if path=='/healthz':
  import json
  sys.exit(0 if r.status==200 and json.loads(r.read(4096)).get('status') in ('alive','expired') else 2)
 sys.exit(0 if r.status==200 and r.read(128)==workspace.encode() else 2)
"""


class PasswordNetwork:
    def __init__(self, runtime):
        self.runtime = runtime
        self.run = runtime._run_docker
        self.config = runtime.settings.get('personal_password_network')

    def pins(self):
        cfg = self.config
        roles = ('gateway', 'session_gateway', 'other_editor', 'unrelated')
        required = {*roles,'probe_image','session_gateway_image','gateway_image',
                    'session_gateway_contract','gateway_contract'}
        if (not isinstance(cfg, dict) or not required.issubset(cfg)
                or not set(cfg).issubset(required|{'max_networks', 'management_network'})
                or type(cfg.get('max_networks',8)) is not int or not 1<=cfg.get('max_networks',8)<=32
                or not all(isinstance(cfg[k], str) and re.fullmatch('[0-9a-f]{64}', cfg[k])
                           for k in (*roles,'gateway_contract','session_gateway_contract'))
                or len({cfg[k] for k in roles}) != 4
                or not all(isinstance(cfg[k],str) and re.fullmatch('sha256:[0-9a-f]{64}',cfg[k])
                           for k in ('probe_image','session_gateway_image','gateway_image'))):
            denied()
        if 'management_network' in cfg:
            name = cfg['management_network']
            if (not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', name)
                    or name in ('none', 'host', 'bridge')):
                denied()
        return cfg

    def participants(self):
        cfg = self.pins()
        roles = ('gateway', 'session_gateway', 'other_editor', 'unrelated')
        rows = json.loads(self.run(['inspect', *(cfg[k] for k in roles)]).stdout)
        if len(rows) != len(roles):
            denied()
        for row, role in zip(rows, roles):
            if row['Id'] != cfg[role] or row['State']['Running'] is not True:
                denied()
            if role in ('gateway','session_gateway'):
                contract = {k:row[k] for k in ('Config','HostConfig','Mounts')}
                # NetworkMode remains the original management network across network connect.
                digest=hashlib.sha256(json.dumps(contract,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                if row['Image']!=cfg[role+'_image'] or digest!=cfg[role+'_contract']:
                    denied()
            if role in ('other_editor','unrelated'):
                mode = row['HostConfig']['NetworkMode']
                if (mode in ('none','host') or mode.startswith('container:')
                        or not row['NetworkSettings']['Networks']):
                    denied()
        if rows[0]['Name'] != '/' + self.runtime.gateway_container:
            denied()
        if not rows[2]['Config']['Labels'].get('team.provisioning.binding'):
            denied()
        management_network = cfg.get('management_network', self.runtime.network)
        gateway_net = rows[0]['NetworkSettings']['Networks'].get(management_network)
        session_net = rows[1]['NetworkSettings']['Networks'].get(management_network)
        cmd=(rows[1]['Config'].get('Entrypoint') or [])+(rows[1]['Config'].get('Cmd') or [])
        if (not gateway_net or not session_net or not gateway_net.get('NetworkID')
                or gateway_net['NetworkID'] != session_net.get('NetworkID')
                or not isinstance(session_net.get('Aliases'), list)
                or 'session-gateway' not in session_net['Aliases']
                or 'app.editor_socket_gateway' not in cmd or '--approved-isolated' not in cmd):
            denied()
        for row in rows[:2]:
            # 既存デフォルト経路の優先度が照合できない旧Engineでは接続しない。
            priorities=[net.get('GwPriority') for net in row['NetworkSettings']['Networks'].values()]
            if (not priorities or any(type(p) is not int for p in priorities)
                    or max(priorities)<=-100):
                denied()
        return cfg

    def create(self, req):
        cfg = self.participants()
        options = json.loads(self.run(['info', '--format', '{{json .SecurityOptions}}']).stdout)
        if 'name=rootless' not in options:
            denied()
        session=json.loads(self.run(['inspect',cfg['session_gateway']]).stdout)[0]
        management_network = cfg.get('management_network', self.runtime.network)
        expected = str(IPv4Address(session['NetworkSettings']['Networks'][management_network]['IPAddress']))
        dns="import socket,sys;sys.exit(0 if {r[4][0] for r in socket.getaddrinfo('session-gateway',8090,type=socket.SOCK_STREAM)}=={sys.argv[1]} else 2)"
        self.run(['run','--rm','--pull','never','--read-only','--cap-drop','ALL','--security-opt',
                  'no-new-privileges:true','--user','65534:65534','--pids-limit','12','--memory','48m',
                  '--network','container:'+cfg['gateway'],'--entrypoint','python',cfg['probe_image'],
                  '-IB','-c',dns,expected])
        count = self.run(['network','ls','--filter','label=team.personal-password-network=v1','--quiet']).stdout.split()
        if len(count) >= cfg.get('max_networks',8):
            raise ProviderUnavailable('Personal Editor network capacity reached')
        net = network_name(self.runtime.prefix, req['workspace_id'])
        # 同名bridgeの引き継ぎや、不明な作成結果の自動再送を行わない。
        self.run(['network', 'create', '--driver', 'bridge',
                  '--opt', 'com.docker.network.bridge.gateway_mode_ipv4=nat',
                  '--label', 'team.personal-password-network=v1',
                  '--label', 'team.provisioning.binding=' + self.runtime._binding(req), net])
        for key in ('gateway', 'session_gateway'):
            self.run(['network', 'connect', '--gw-priority=-100', net, cfg[key]])

    def topology(self, req, *, stopped_editor_id=None):
        cfg = self.participants()
        ws = req['workspace_id']
        network = network_name(self.runtime.prefix, ws)
        editor = json.loads(self.run(['inspect', self.runtime._container_name(ws)]).stdout)[0]
        net = json.loads(self.run(['network', 'inspect', network]).stdout)[0]
        host = editor['HostConfig']
        stopped = (stopped_editor_id is not None and editor['Id'] == stopped_editor_id
                   and editor['State']['Status'] == 'exited')
        expected = {cfg['gateway'], cfg['session_gateway']}
        if not stopped:
            expected.add(editor['Id'])
        if (net['Name'] != network or net['Driver'] != 'bridge' or net['Scope'] != 'local'
                or net['EnableIPv6'] or net['Options'].get('com.docker.network.bridge.gateway_mode_ipv4') != 'nat'
                or net['Labels'].get('team.personal-password-network') != 'v1'
                or net['Labels'].get('team.provisioning.binding') != self.runtime._binding(req)
                or set(net['Containers']) != expected or editor['Id'] in {cfg['other_editor'],cfg['unrelated']}
                or set(editor['NetworkSettings']['Networks']) != {network}
                or editor['NetworkSettings']['Networks'][network]['NetworkID'] != net['Id']
                or editor['Config']['Labels'].get('team.provisioning.binding') != self.runtime._binding(req)
                or editor['Image'] != self.runtime.editor_image or not (editor['State']['Running'] is True or stopped)
                or host['NetworkMode'] != network or host['Privileged'] or host['CapAdd']
                or host['CapDrop'] != ['ALL'] or host['PortBindings'] or host['PublishAllPorts']
                or any((editor['NetworkSettings']['Ports'] or {}).values())):
            denied()
        if stopped:
            return editor['Id'], net['Id'], None, editor['State']['StartedAt'], editor['RestartCount']
        address = IPv4Address(editor['NetworkSettings']['Networks'][network]['IPAddress'])
        if not address.is_private or address.is_loopback or address.is_unspecified:
            denied()
        return editor['Id'], net['Id'], str(address), editor['State']['StartedAt'], editor['RestartCount']

    def measure(self, req, *, ready=False):
        cfg = self.pins()
        before = self.topology(req)
        def probe(role):
            mode = 'allow' if role in ('gateway', 'session_gateway') else 'deny'
            # 各接続元のnetnsだけを借りる。利用者コンテナ内のバイナリの判定を信頼しない。
            return self.run(['run', '--rm', '--pull', 'never', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges:true', '--user', '65534:65534', '--pids-limit', '12',
                '--memory', '48m', '--network', 'container:' + cfg[role], '--entrypoint', 'python',
                cfg['probe_image'], '-IB', '-c', PROBE, '/healthz' if ready else '/isolation-check',
                before[2], mode, req['workspace_id'], self.runtime._request_alias(req)], check=False)
        # 存在がまだ証明されていないlistenerに対する接続失敗は拒否の証拠にならない。
        with ThreadPoolExecutor(max_workers=2) as pool:
            def pair(roles):
                checks = [pool.submit(copy_context().run,probe,role) for role in roles]
                return all(future.result().returncode == 0 for future in checks)
            gateways = ('gateway','session_gateway')
            if not pair(gateways):
                time.sleep(min(.2,self.runtime._remaining(.2)))
                if not pair(gateways):
                    denied()
            if not pair(('other_editor','unrelated')) or not pair(gateways):
                denied()
        if self.topology(req) != before:
            denied()
        return before
