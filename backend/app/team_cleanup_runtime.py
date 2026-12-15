"""Signed, identity-pinned reclamation of one provisioned workspace. Runs only in the Provisioner."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from app.editor_password_network import PasswordNetwork, network_name
from app.ready_password_runtime import save_record
from app.submission_ledger import private_parent
from app.submission_provider import ProviderUnavailable
from app.workspace_bootstrap import private_bytes


def require(condition):
    if not condition:
        raise ProviderUnavailable('Team cleanup identity or completion is unverified')


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class WorkspaceAssets:
    def __init__(self, runtime, req):
        self.rt = runtime
        self.req = req
        self.ws = req['workspace_id']
        self.personal = 'editor_password' in req
        self.suspension = req.get('suspension')
        self.binding = runtime._binding(req)
        self.context = {k: req[k] for k in ('team_id', 'project_id', 'task_id', 'member_id', 'basis_id',
                                            'workspace_id', 'source_generation', 'operation_id', 'request_id')}
        if self.personal:
            require(req['editor_password']['request_id'] == req['request_id'])
            self.context['editor_password'] = req['editor_password']
        if self.suspension:
            self.context['suspension'] = self.suspension
        require(runtime.collector_root and runtime.host_collector_root and runtime.rootless_helper_image)
        _, ws_root = runtime._member_workspaces_roots(req['member_id'])
        self.roots = {'workspace': ws_root, 'manifest': ws_root,
                      'runtime': runtime.host_runtime_root, 'collector': runtime.host_collector_root}
        require(all(root.is_absolute() and root != Path('/') and '..' not in root.parts and ',' not in str(root)
                    for root in self.roots.values()))
        require(len(set(self.roots.values())) == 3)
        self.helper = Path(__file__).with_name('team_cleanup_files.py').read_text(encoding='utf-8')
        self.names = {'editor': runtime._container_name(self.ws), 'collector': runtime._collector_container_name(self.ws)}
        self.files = ('workspace', 'runtime', 'collector', 'manifest')

    def file(self, kind, inventory, *, erase=False):
        root = self.roots[kind]
        request = dict(action='erase' if erase else 'inspect', kind=kind, context=self.context)
        if erase:
            request['pin'] = inventory['files'][kind]
        # Reuse the fixed rootless helper; no socket, secrets, user modules, shared network or host port.
        args = ['docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only',
                '--log-driver', 'none', '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE',
                '--security-opt', 'no-new-privileges:true', '--memory', '64m', '--pids-limit', '16',
                '--mount', f'type=bind,src={root},dst=/assets' + ('' if erase else ',readonly'),
                '--entrypoint', 'python', inventory['helper'], '-IB', '-c', self.helper]
        result = self.rt._run_command(args, input=json.dumps(request), capture_output=True, text=True, timeout=20)
        require(result.returncode == 0)
        return json.loads(result.stdout)

    def verify_consumers(self, inventory):
        roots = [self.roots['workspace'] / ('w-' + self.ws),
                 self.roots['manifest'] / ('m-' + self.ws + '.json'),
                 self.roots['runtime'] / self.ws, self.roots['collector'] / self.ws]
        trusted = self.rt.settings.get('team_cleanup_management_containers', [])
        require(isinstance(trusted, list) and all(isinstance(cid, str) and re.fullmatch('[0-9a-f]{64}', cid)
                                                  for cid in trusted))
        # Include stopped containers: their mounts can become active on restart. Only explicitly pinned
        # management consumers may hold an ancestor mount; an overlapping task mount always blocks.
        ids = self.rt._run_docker(['ps', '-aq', '--no-trunc']).stdout.split()
        others = [cid for cid in ids if cid not in inventory['ids'].values()]
        if not others:
            return
        lines = self.rt._run_docker(['inspect', '--type', 'container', '--format',
                                     '{{.Id}} {{json .Mounts}}', *others]).stdout.splitlines()
        require(len(lines) == len(others))
        for expected_id, line in zip(others, lines):
            cid, mounts = line.split(' ', 1)
            require(cid == expected_id)
            for mount in json.loads(mounts):
                if mount['Type'] != 'bind':
                    continue
                source = Path(mount['Source'])
                for target in roots:
                    require(not source.is_relative_to(target))
                    if target.is_relative_to(source):
                        require(cid in trusted)

    def suspended_collector(self):
        path = self.rt.routes_file.parent / 'editor-availability' / (self.ws + '.json')
        record = json.loads(private_bytes(str(path), 8192))
        require(record['state'] == 'SUSPENDED' and record['context'] == {
            **self.suspension, 'request_id': self.req['request_id'], 'binding': self.binding,
            'credential': self.req.get('editor_password')})
        return record['collector_id']

    def inspect(self):
        runtime = self.rt
        require(self.ws not in runtime.static_routes)
        stopped = self.suspension['container_id'] if self.suspension else None
        expected = runtime._check_recovery_containers(self.req, stopped_editor_id=stopped)
        if self.suspension:
            from app.editor_availability_runtime import clean_exit, measure_saved_files
            require(expected == (stopped, self.suspended_collector()))
            require(measure_saved_files(runtime, self.req) == self.suspension['files'])
        require(runtime._lookup_runtime(self.req, stopped_editor_id=stopped) is not None)
        rows = json.loads(runtime._run_docker(['inspect', *self.names.values()]).stdout)
        require(len(rows) == 2)
        ids = {}
        for (role, name), row in zip(self.names.items(), rows):
            require(row['Name'] == '/' + name and row['Config']['Labels'].get('team.provisioning.binding') == self.binding)
            require(re.fullmatch('[0-9a-f]{64}', row['Id']))
            ids[role] = row['Id']
        require((ids['editor'], ids['collector']) == expected)
        if stopped:
            require(clean_exit(rows[0]['State']))
        helper = json.loads(runtime._run_docker(['image', 'inspect', runtime.rootless_helper_image]).stdout)[0]['Id']
        require(re.fullmatch('sha256:[0-9a-f]{64}', helper))
        inventory = {'ids': ids, 'helper': helper, 'roots': {k: str(v) for k, v in self.roots.items()},
                     'network': None, 'gateways': [], 'files': {}}
        self.verify_consumers(inventory)
        if self.personal:
            network = PasswordNetwork(runtime)
            _, inventory['network'], *_ = network.topology(self.req, stopped_editor_id=stopped)
            pin = network.pins()
            inventory['gateways'] = [pin['gateway'], pin['session_gateway']]
        for k in self.files:
            target = self.file(k, inventory)
            require(target is not None)
            inventory['files'][k] = target
        inventory['evidence'] = self.evidence()
        return inventory

    def evidence(self):
        # Receipts stay intact until all live assets have been reclaimed. Read private metadata
        # in the Provisioner only; never return prior credential envelopes, bodies or paths via RPC.
        reports = {}
        receipt = self.rt.routes_file.parent / 'provisioning-receipts' / (self.ws + '.json')
        if os.path.lexists(receipt):
            raw = private_bytes(str(receipt), 4096)
            require(json.loads(raw).get('binding') == self.binding)
            reports['provisioning-receipts/' + receipt.name] = hashlib.sha256(raw).hexdigest()
        rollouts = self.rt.routes_file.parent / 'password-rollouts'
        if os.path.lexists(rollouts):
            private_parent(rollouts / 'inspection')
            for path in rollouts.glob('*.json'):
                raw = private_bytes(str(path), 8192)
                record = json.loads(raw)
                if record['context'].get('runtime_binding') == self.binding:
                    require(record['state'] == 'VERIFIED'
                            and path.name == record['context']['operation_id'] + '.json')
                    reports['password-rollouts/' + path.name] = hashlib.sha256(raw).hexdigest()
        return reports

    def steps(self, inventory):
        steps = ['route', 'stop_editor', 'stop_collector', 'remove_editor', 'remove_collector']
        if inventory['network']:
            steps.extend(['disconnect_0', 'disconnect_1', 'remove_network'])
        return steps + list(self.files) + sorted(inventory['evidence'])

    def container(self, role, inventory):
        # A failed inspect is not evidence of absence. Require a successful daemon listing by ID AND name.
        name = self.names[role]
        cid = inventory['ids'][role]
        listing = self.rt._run_docker(['ps', '-a', '--no-trunc', '--format', '{{.ID}} {{.Names}}']).stdout
        matches = [l.split() for l in listing.splitlines() if l.split()[0] == cid or l.split()[1] == name]
        if not matches:
            return None
        require(matches == [[cid, name]])
        row = json.loads(self.rt._run_docker(['inspect', '--type', 'container', cid]).stdout)[0]
        require(row['Id'] == cid and row['Name'] == '/' + name
                and row['Config']['Labels'].get('team.provisioning.binding') == self.binding)
        require(row['State']['Status'] in ('running', 'exited'))
        if role == 'editor' and self.suspension:
            require(row['State']['Status'] == 'exited')
        return row['State']['Status']

    def network(self, inventory):
        nid = inventory['network']
        name = network_name(self.rt.prefix, self.ws)
        listing = self.rt._run_docker(['network', 'ls', '--no-trunc', '--format', '{{.ID}} {{.Name}}']).stdout
        matches = [l.split() for l in listing.splitlines() if l.split()[0] == nid or l.split()[1] == name]
        if not matches:
            return None
        require(matches == [[nid, name]])
        row = json.loads(self.rt._run_docker(['network', 'inspect', nid]).stdout)[0]
        require(row['Id'] == nid and row['Name'] == name and row['Driver'] == 'bridge'
                and name != self.rt.network and row['Labels'].get('team.personal-password-network') == 'v1'
                and row['Labels'].get('team.provisioning.binding') == self.binding)
        members = set(row['Containers'])
        require(members.issubset(inventory['gateways']))
        return members

    def done(self, step, rec):
        inv = rec['inventory']
        if step == 'route':
            routes = json.loads(self.rt.routes_file.read_text())
            if self.ws in routes:
                require(routes[self.ws] == f'ws://{self.rt._request_alias(self.req)}:8080')
                return False
            result = self.rt._run_docker(['exec', self.rt.gateway_container, 'curl', '--silent', '--fail',
                                          '--max-time', '1', '--noproxy', '*', '--unix-socket',
                                          '/tmp/provision-reload.sock', 'http://localhost/generation'])
            require(result.stdout == rec['activation'])
            return True
        if step in self.files:
            current = self.file(step, inv)
            require(current is None or current == inv['files'][step])
            return current is None
        if step in inv['evidence']:
            evidence = self.evidence()
            require(step not in evidence or evidence[step] == inv['evidence'][step])
            return step not in evidence
        if step.startswith(('stop_', 'remove_')) and step != 'remove_network':
            action, role = step.split('_')
            state = self.container(role, inv)
            return state is None or (action == 'stop' and state == 'exited')
        members = self.network(inv)
        if step == 'remove_network':
            return members is None
        return members is None or inv['gateways'][int(step[-1])] not in members

    def perform(self, step, rec):
        inv = rec['inventory']
        if step == 'route':
            routes = json.loads(self.rt.routes_file.read_text())
            require(routes.get(self.ws) == f'ws://{self.rt._request_alias(self.req)}:8080')
            self.rt._write_routes_and_reload({self.ws: None}, expected=routes, activation=rec['activation'])
            require(json.loads(self.rt.routes_file.read_text()) == {k:v for k,v in routes.items() if k != self.ws})
        elif step in self.files:
            require(all(self.container(role, inv) is None for role in self.names))
            self.verify_consumers(inv)
            self.file(step, inv, erase=True)
        elif step in inv['evidence']:
            require(self.evidence().get(step) == inv['evidence'][step])
            path = self.rt.routes_file.parent / step
            path.unlink()
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        elif step.startswith('stop_'):
            self.rt._run_docker(['stop', '--time', '5', inv['ids'][step[5:]]])
        elif step.startswith('disconnect_'):
            self.rt._run_docker(['network', 'disconnect', inv['network'], inv['gateways'][int(step[-1])]])
        elif step == 'remove_network':
            require(self.network(inv) == set())
            self.rt._run_docker(['network', 'rm', inv['network']])
        else:
            role = step[7:]
            require(self.container(role, inv) == 'exited')
            self.rt._run_docker(['rm', inv['ids'][role]])

    def absent(self, inv):
        require(self.ws not in json.loads(self.rt.routes_file.read_text()))
        require(all(self.container(role, inv) is None for role in self.names))
        require(not inv['network'] or self.network(inv) is None)
        require(all(self.file(k, inv) is None for k in self.files))
        require(not self.evidence())


def cleanup(runtime, req):
    import fcntl
    assets = WorkspaceAssets(runtime, req)
    parent = runtime.routes_file.parent / 'team-cleanups'
    parent.mkdir(mode=0o700, exist_ok=True)
    path = parent / (assets.ws + '.json')
    private_parent(path)
    lock = os.open(path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # 休止・再開と同じロックで、削除台帳の確定まで状態変化を防ぐ。
        directory = runtime.routes_file.parent / 'editor-availability'
        directory.mkdir(mode=0o700, exist_ok=True)
        gate = directory / (assets.ws + '.lock')
        private_parent(gate)
        with os.fdopen(os.open(gate, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'rb') as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if assets.suspension:
                assets.suspended_collector()
            else:
                runtime._guard_editor_availability(req)
            return advance(assets, req, path)
    finally:
        os.close(lock)


def advance(assets, req, path):
    action = req['operation']
    record = json.loads(private_bytes(str(path), 32768)) if path.exists() else None
    if record is None:
        if action == 'CLEANUP_STATUS':
            return {'state': 'MISSING', 'pins': req['pins']}
        require(action == 'CLEANUP_INSPECT')
        inv = assets.inspect()
        pins = {'editor_id': inv['ids']['editor'], 'collector_id': inv['ids']['collector'],
                'network_id': inv['network'], 'inventory_sha256': checksum(inv)}
        record = dict(context=assets.context, inventory=inv, pins=pins, completed=0, pending=None,
                      activation=secrets.token_hex(24))
        save_record(path, record)
    require(record['context'] == assets.context and (action == 'CLEANUP_INSPECT' or req['pins'] == record['pins']))
    inv = record['inventory']
    require(inv['roots'] == {k:str(v) for k,v in assets.roots.items()})
    steps = assets.steps(inv)
    def reply(state):
        return {'pins': record['pins'], 'state': state}
    while record['completed'] < len(steps):
        step = steps[record['completed']]
        if record['pending']:
            # If the action may have run, only its verified postcondition permits progress.
            require(record['pending'] == step)
            if not assets.done(step, record):
                return reply('UNKNOWN')
        elif action != 'CLEANUP_APPLY':
            return reply('PREPARED' if record['completed'] == 0 else 'IN_PROGRESS')
        else:
            if record['completed'] == 0:
                require(assets.inspect() == inv)
            if not assets.done(step, record):
                record['pending'] = step
                save_record(path, record)
                assets.perform(step, record)
                if not assets.done(step, record):
                    return reply('UNKNOWN')
        record.update(completed=record['completed'] + 1, pending=None)
        save_record(path, record)
    assets.absent(inv)
    return reply('COMPLETE')
