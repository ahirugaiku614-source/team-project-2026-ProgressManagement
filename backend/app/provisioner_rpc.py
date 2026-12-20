"""Phase 2: Webバックエンドと隔離プロビジョニングワーカー間の狭義HMAC-RPC境界。

バックエンドへDockerソケットを公開せず、許可されたUUID・メンバーID・世代のみを
署名付きUDS RPCでプロビジョニングワーカーへ伝達する。ホスト名・URL・パスは送らない。
"""
from dataclasses import dataclass, field
import hashlib
import hmac
from pathlib import PurePosixPath
import re
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from app.submission_provider import ProviderUnavailable
from app.submission_rpc import RPCKeys, canonical, pack, reject, unpack, uuid_text

_SAFE_HOST_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$')
_SAFE_CONTAINER_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$')


def validate_internal_upstream(url, *, allowed_schemes=('ws', 'http')):
    """プロビジョナーが登録する内部upstream URLを検証する。外部/不正URLは拒否する。"""
    if not isinstance(url, str) or len(url) > 256:
        raise ProviderUnavailable('Invalid upstream endpoint')
    parsed = urlsplit(url)
    if (parsed.scheme not in allowed_schemes or parsed.username or parsed.password
            or not parsed.hostname or not _SAFE_HOST_RE.match(parsed.hostname)
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ProviderUnavailable('Invalid upstream endpoint')
    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ProviderUnavailable('Invalid upstream port')
    return url.rstrip('/')


def validate_internal_socket_path(path):
    if (not isinstance(path, str) or len(path) > 256 or not path.startswith('/')
            or '\x00' in path or '..' in PurePosixPath(path).parts
            or str(PurePosixPath(path)) != path):
        raise ProviderUnavailable('Invalid collector endpoint')
    return path


def validate_container_name(name):
    if not isinstance(name, str) or not _SAFE_CONTAINER_RE.match(name):
        raise ProviderUnavailable('Invalid container name')
    return name


@dataclass(frozen=True)
class ProvisionedRuntime:
    editor_upstream: str
    collector_endpoint: str
    container_name: str


@dataclass(frozen=True)
class PersonalCredential:
    request_id: str
    version: int
    phc: str | None = field(default=None, repr=False)

    def metadata(self):
        return {'request_id': self.request_id, 'version': self.version}


def validate_personal(value, *, provision):
    fields = {'request_id', 'version', 'phc'} if provision else {'request_id', 'version'}
    if not isinstance(value, dict) or set(value) != fields:
        reject()
    uuid_text(value['request_id'])
    _positive_int(value['version'])
    if provision and (not isinstance(value['phc'], str) or not re.fullmatch(
            r'\$argon2id\$v=19\$m=32768,t=3,p=1\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}', value['phc'])):
        reject()

ROLLOUT_OPS = {"PASSWORD_INSPECT", "PASSWORD_APPLY", "PASSWORD_STATUS"}
CLEANUP_OPS = {"CLEANUP_INSPECT", "CLEANUP_APPLY", "CLEANUP_STATUS"}
AVAILABILITY_OPS = {"AVAILABILITY_SUSPEND", "AVAILABILITY_RESUME", "AVAILABILITY_STATUS"}
AVAILABILITY_STATES = {"MISSING", "DRAINING", "STOP_REQUESTED", "SUSPENDED", "START_REQUESTED", "RESUMED"}


def validate_availability(value):
    if not isinstance(value, dict) or set(value) != {"operation_id", "container_id", "files"}:
        reject()
    uuid_text(value["operation_id"])
    for key in ("container_id", "files"):
        if not isinstance(value[key], str) or not re.fullmatch("[0-9a-f]{64}", value[key]):
            reject()


def validate_cleanup_pins(value):
    if not isinstance(value, dict) or set(value) != {"editor_id", "collector_id", "network_id", "inventory_sha256"}:
        reject()
    for key, pin in value.items():
        if key == "network_id" and pin is None:
            continue
        if not isinstance(pin, str) or not re.fullmatch("[0-9a-f]{64}", pin):
            reject()
    if value["editor_id"] == value["collector_id"]:
        reject()


def validate_rollout(value, operation, deployed):
    keys = {"operation_id", "container_id", "target_version"}
    if operation != "PASSWORD_INSPECT":
        keys.update(("files", "binding"))
    if operation == "PASSWORD_APPLY":
        keys.add("phc")
    if not isinstance(value, dict) or set(value) != keys:
        reject()
    uuid_text(value["operation_id"])
    for name in ("container_id", "files", "binding"):
        if name in keys and (not isinstance(value[name], str) or not re.fullmatch("[0-9a-f]{64}", value[name])):
            reject()
    _positive_int(value["target_version"])
    if value["target_version"] <= deployed["version"]:
        reject()
    if "phc" in keys:
        validate_personal({**deployed, "phc": value["phc"]}, provision=True)


MAX_FRAME = 64 * 1024
REQUEST_DOMAIN = b'PROVISIONER_REQUEST_V1\0'
RESPONSE_DOMAIN = b'PROVISIONER_RESPONSE_V1\0'


def _positive_int(value):
    if type(value) is not int or value <= 0:
        reject()
    return value


def validate_provision_request(request, now):
    if not isinstance(request, dict):
        reject()
    fields = {
        'version', 'operation', 'workspace_id', 'basis_id',
        'member_id', 'team_id', 'project_id', 'task_id',
        'source_generation', 'issued_at', 'expires_at', 'nonce', 'authorization',
    }
    if request.get('operation') == 'RECOVER':
        fields.add('request_id')
        uuid_text(request.get('request_id'))
    if request.get('operation') in AVAILABILITY_OPS:
        fields.update(('request_id', 'availability'))
        uuid_text(request.get('request_id'))
        validate_availability(request.get('availability'))
    if request.get('operation') in CLEANUP_OPS:
        fields.update(('operation_id', 'request_id'))
        if 'suspension' in request:
            fields.add('suspension')
            validate_availability(request['suspension'])
        uuid_text(request.get('operation_id'))
        uuid_text(request.get('request_id'))
        if request['operation'] != 'CLEANUP_INSPECT':
            fields.add('pins')
            validate_cleanup_pins(request.get('pins'))
    if request.get("operation") in ROLLOUT_OPS:
        fields.add("rollout")
        validate_personal(request.get("editor_password"), provision=False)
        validate_rollout(request.get("rollout"), request["operation"], request["editor_password"])
    if 'editor_password' in request:
        if request.get('operation') not in {'PROVISION', 'LOOKUP', 'RECOVER'} | ROLLOUT_OPS | CLEANUP_OPS | AVAILABILITY_OPS:
            reject()
        fields.add('editor_password')
        personal = request['editor_password']
        carries_hash = request['operation'] == 'PROVISION' or (
            request['operation'] == 'RECOVER' and isinstance(personal, dict) and 'phc' in personal)
        validate_personal(personal, provision=carries_hash)
        if request['operation'] in {'RECOVER'} | AVAILABILITY_OPS and personal['request_id'] != request['request_id']:
            reject()
    if set(request) != fields:
        reject()
    if request['version'] != 1 or request['operation'] not in {'PROVISION', 'VERIFY', 'RETIRE', 'LOOKUP', 'RECOVER', 'PASSWORD_CAPABILITY'} | ROLLOUT_OPS | CLEANUP_OPS | AVAILABILITY_OPS:
        reject()
    for name in ('workspace_id', 'basis_id', 'nonce'):
        uuid_text(request[name])
    for name in ('member_id', 'team_id', 'project_id', 'task_id', 'source_generation'):
        _positive_int(request[name])
    if (type(request['issued_at']) is not int or type(request['expires_at']) is not int
            or not request['issued_at'] <= now < request['expires_at'] <= request['issued_at'] + 20):
        reject()


def authorization_signature(key, request):
    if not isinstance(key, bytes) or len(key) < 32:
        reject()
    body = {k: v for k, v in request.items() if k != 'authorization'}
    return hmac.new(key, b'PROVISIONER_AUTH_V1\0' + canonical(body), hashlib.sha256).hexdigest()


class ProvisionerAuthorizationIssuer:
    def __init__(self, key):
        if not isinstance(key, bytes) or len(key) < 32:
            reject()
        self.key = key

    def issue(self, request):
        return authorization_signature(self.key, request)


class ProvisionerAuthorizationVerifier:
    def __init__(self, key):
        if not isinstance(key, bytes) or len(key) < 32:
            reject()
        self.key = key

    def __call__(self, request):
        sig = request.get('authorization')
        return isinstance(sig, str) and hmac.compare_digest(sig, authorization_signature(self.key, request))


class ProvisionerRPCServer:
    """UDS経由で署名済みプロビジョニング要求のみを受け付けるワーカー側ディスパッチャ。"""

    def __init__(self, keys, authorize, executor, *, clock=time.time):
        if not isinstance(keys, RPCKeys) or not isinstance(authorize, ProvisionerAuthorizationVerifier):
            reject()
        if authorize.key in (keys.request_key, keys.response_key):
            reject()
        self.keys = keys
        self.authorize = authorize
        self.executor = executor
        self.clock = clock

    def handle(self, frame):
        req = unpack(frame, self.keys.request_key, REQUEST_DOMAIN, MAX_FRAME)
        validate_provision_request(req, int(self.clock()))
        if self.authorize(req) is not True:
            reject()
        op = req['operation']
        if op in CLEANUP_OPS:
            payload = self.executor.team_cleanup(req)
            if 'suspension' in req:
                payload['suspension'] = req['suspension']
            payload.update({k: req[k] for k in ('workspace_id', 'basis_id', 'team_id', 'project_id',
                                                  'task_id', 'member_id', 'source_generation', 'request_id', 'operation_id')})
        elif op in ROLLOUT_OPS:
            payload = self.executor.password_rollout(req)
        elif op in AVAILABILITY_OPS:
            payload = {
                "state": self.executor.change_editor_availability(req),
                "workspace_id": req["workspace_id"],
                "request_id": req["request_id"],
                "availability": req["availability"],
            }
        elif op == 'PASSWORD_CAPABILITY':
            payload = {'supported': self.executor.supports_personal_password()}
        elif op == 'PROVISION':
            runtime = self.executor.provision(req)
            if not isinstance(runtime, ProvisionedRuntime):
                reject()
            payload = {
                'workspace_id': req['workspace_id'],
                'basis_id': req['basis_id'],
                'editor_upstream': validate_internal_upstream(runtime.editor_upstream, allowed_schemes=('ws', 'http')),
                'collector_endpoint': validate_internal_socket_path(runtime.collector_endpoint),
                'container_name': validate_container_name(runtime.container_name),
            }
        elif op == 'LOOKUP':
            # 署名済みフレームの生成まで、実行側の変更監視を継続する。
            def reply(runtime):
                payload = {'workspace_id': req['workspace_id'], 'ready': runtime is not None}
                if runtime is not None:
                    payload.update(editor_upstream=validate_internal_upstream(runtime.editor_upstream),
                                   collector_endpoint=validate_internal_socket_path(runtime.collector_endpoint),
                                   container_name=validate_container_name(runtime.container_name))
                return self._pack_reply(req, payload)

            guarded = getattr(type(self.executor), 'lookup_and_reply', None)
            if guarded is not None:
                return self.executor.lookup_and_reply(req, reply)
            return reply(self.executor.lookup(req))
        elif op == 'RECOVER':
            self.executor.recover(req)
            payload = {'workspace_id': req['workspace_id'], 'request_id': req['request_id']}
        elif op == 'VERIFY':
            alive = bool(self.executor.verify_alive(req))
            payload = {'workspace_id': req['workspace_id'], 'alive': alive}
        else:
            self.executor.retire(req)
            payload = {'workspace_id': req['workspace_id'], 'retired': True}
        return self._pack_reply(req, payload)

    def _pack_reply(self, req, payload):
        op = req['operation']
        if 'editor_password' in req:
            payload['editor_password'] = {k: req['editor_password'][k] for k in ('request_id', 'version')}
        return pack({'nonce': req['nonce'], 'operation': op, **payload},
                    self.keys.response_key, RESPONSE_DOMAIN, MAX_FRAME)


class RemoteProvisionerDriver:
    """バックエンド側ドライバー。Dockerソケットを持たず署名済みUDS RPCのみ送信する。"""

    def __init__(self, keys, transport, auth_key, *, clock=time.time):
        if not isinstance(keys, RPCKeys):
            raise ProviderUnavailable('Provisioner keys required')
        self.keys = keys
        self.transport = transport
        self.issuer = ProvisionerAuthorizationIssuer(auth_key)
        self.clock = clock

    def _call(self, operation, workspace_id, basis_id, member_id, team_id, project_id, task_id, source_generation, *, request_id=None, credential=None, rollout=None, cleanup=None, availability=None):
        now = int(self.clock())
        nonce = str(uuid4())
        req = {
            'version': 1,
            'operation': operation,
            'workspace_id': str(UUID(workspace_id)),
            'basis_id': str(UUID(basis_id)),
            'member_id': int(member_id),
            'team_id': int(team_id),
            'project_id': int(project_id),
            'task_id': int(task_id),
            'source_generation': int(source_generation),
            'issued_at': now,
            'expires_at': now + 15,
            'nonce': nonce,
            'authorization': '',
        }
        if rollout is not None:
            req["rollout"] = rollout
        if cleanup is not None:
            req.update(cleanup)
        if availability is not None:
            req["availability"] = availability
        if request_id is not None:
            req['request_id'] = str(UUID(request_id))
        if credential is not None:
            req['editor_password'] = credential.metadata()
            carries_hash = operation == 'PROVISION' or (operation == 'RECOVER' and credential.phc is not None)
            if carries_hash:
                req['editor_password']['phc'] = credential.phc
            validate_personal(req['editor_password'], provision=carries_hash)
        req['authorization'] = self.issuer.issue(req)
        from app.submission_uds import UnixSocketTransport
        raw_frame = pack(req, self.keys.request_key, REQUEST_DOMAIN, MAX_FRAME)
        if isinstance(self.transport, UnixSocketTransport):
            max_to = getattr(self.transport, 'max_timeout', 10)
            rpc_timeout = max_to if operation in {'PROVISION', 'RECOVER'} | ROLLOUT_OPS | CLEANUP_OPS | AVAILABILITY_OPS else min(10, max_to)
            raw_reply = self.transport.exchange(
                raw_frame, timeout=rpc_timeout, max_response=MAX_FRAME + 4,
                distinguish_timeout=(operation == 'PROVISION'),
            )
        else:
            raw_reply = self.transport.exchange(raw_frame)
        reply = unpack(
            raw_reply,
            self.keys.response_key, RESPONSE_DOMAIN, MAX_FRAME,
        )
        if not isinstance(reply, dict) or reply.get('nonce') != nonce or reply.get('operation') != operation:
            raise ProviderUnavailable('Provisioner response mismatch')
        if credential is not None and reply.get('editor_password') != credential.metadata():
            raise ProviderUnavailable('Credential binding mismatch')
        return reply

    def password_rollout(self, operation, spec, parameters):
        if operation not in ROLLOUT_OPS:
            reject()
        reply = self._call(operation,spec.workspace_id,spec.basis_id,spec.member_id,
                           spec.team_id,spec.project_id,spec.task_id,spec.source_generation,
                           credential=spec.credential,rollout=parameters)
        if (reply.get("operation_id") != parameters["operation_id"]
                or reply.get("container_id") != parameters["container_id"]):
            raise ProviderUnavailable("Rollout response mismatch")
        return reply

    def editor_availability(self, spec, request_id, operation_id, action, *, container_id, files):
        operation = "AVAILABILITY_" + action.upper()
        if operation not in AVAILABILITY_OPS:
            reject()
        pins = {"operation_id": operation_id, "container_id": container_id, "files": files}
        validate_availability(pins)
        reply = self._call(operation, spec.workspace_id, spec.basis_id, spec.member_id, spec.team_id,
                           spec.project_id, spec.task_id, spec.source_generation, request_id=request_id,
                           credential=getattr(spec, "credential", None), availability=pins)
        if ((reply.get("workspace_id"), reply.get("request_id"), reply.get("availability"))
                != (spec.workspace_id, request_id, pins)
                or reply.get("state") not in AVAILABILITY_STATES):
            raise ProviderUnavailable("Editor availability response mismatch")
        return reply["state"]

    def supports_personal_password(self, spec):
        reply = self._call('PASSWORD_CAPABILITY', spec.workspace_id, spec.basis_id, spec.member_id,
                           spec.team_id, spec.project_id, spec.task_id, spec.source_generation)
        return reply.get('supported') is True

    def team_cleanup(self, spec, request_id, operation_id, action, pins=None, *, suspension=None):
        operation = 'CLEANUP_' + action
        if operation not in CLEANUP_OPS:
            reject()
        uuid_text(operation_id)
        cleanup = {'operation_id': operation_id}
        if suspension is not None:
            validate_availability(suspension)
            cleanup['suspension'] = suspension
        if action != 'INSPECT':
            validate_cleanup_pins(pins)
            cleanup['pins'] = pins
        fields = ('workspace_id', 'basis_id', 'member_id', 'team_id', 'project_id', 'task_id', 'source_generation')
        reply = self._call(operation, *(getattr(spec, k) for k in fields), request_id=request_id,
                           credential=getattr(spec, 'credential', None), cleanup=cleanup)
        if (any(reply.get(k) != getattr(spec, k) for k in fields)
                or (reply.get('request_id'), reply.get('operation_id')) != (request_id, operation_id)
                or reply.get('state') not in ('MISSING', 'PREPARED', 'IN_PROGRESS', 'UNKNOWN', 'COMPLETE')):
            reject()
        validate_cleanup_pins(reply.get('pins'))
        if (reply.get('suspension') != suspension
                or suspension is not None and reply['pins']['editor_id'] != suspension['container_id']):
            reject()
        if pins is not None and reply['pins'] != pins:
            reject()
        return {'state': reply['state'], 'pins': reply['pins']}

    def provision(self, spec):
        reply = self._call(
            'PROVISION', spec.workspace_id, spec.basis_id,
            spec.member_id, spec.team_id, spec.project_id, spec.task_id, spec.source_generation,
            credential=getattr(spec, 'credential', None),
        )
        return ProvisionedRuntime(
            editor_upstream=validate_internal_upstream(reply.get('editor_upstream'), allowed_schemes=('ws', 'http')),
            collector_endpoint=validate_internal_socket_path(reply.get('collector_endpoint')),
            container_name=validate_container_name(reply.get('container_name')),
        )

    def verify_alive(self, row):
        reply = self._call(
            'VERIFY', row.workspace_id, row.basis_id,
            row.member_id, row.team_id, row.project_id, row.task_id, row.source_generation,
        )
        return reply.get('alive') is True

    def lookup(self, spec):
        reply=self._call('LOOKUP',spec.workspace_id,spec.basis_id,spec.member_id,
            spec.team_id,spec.project_id,spec.task_id,spec.source_generation,credential=getattr(spec,'credential',None))
        if reply.get('workspace_id')!=spec.workspace_id:raise ProviderUnavailable('Provisioning evidence mismatch')
        if reply.get('ready') is not True:return None
        return ProvisionedRuntime(validate_internal_upstream(reply.get('editor_upstream')),
            validate_internal_socket_path(reply.get('collector_endpoint')),validate_container_name(reply.get('container_name')))

    def recover(self, spec, request_id):
        reply = self._call('RECOVER', spec.workspace_id, spec.basis_id, spec.member_id,
                           spec.team_id, spec.project_id, spec.task_id, spec.source_generation,
                           request_id=request_id, credential=getattr(spec, 'credential', None))
        if (reply.get('workspace_id'), reply.get('request_id')) != (spec.workspace_id, request_id):
            raise ProviderUnavailable('Recovery response mismatch')

    def retire(self, row):
        self._call(
            'RETIRE', row.workspace_id, row.basis_id,
            row.member_id, row.team_id, row.project_id, row.task_id, row.source_generation,
        )
