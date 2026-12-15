"""Phase 2 & Phase 4: 自動作業環境プロビジョナー・動的ルーティング・世代保持の検証。"""
import sys
import unittest
from unittest.mock import patch
from pathlib import Path
from uuid import uuid4

from app import models
from app.editor_socket_gateway import SocketGateway
from app.submission_provider import ProviderUnavailable
from app.task_review import TaskReviewError
from app.work_environment import SnapshotEditingSessions, WorkEnvironment
from app.workspace_provisioner import (
    DeniedProvisioner,
    ProvisionedRuntime,
    ProvisioningPolicy,
    WorkspaceProvisioner,
    validate_internal_upstream,
)
import test_work_environment as fixtures


class FakeRuntimeDriver:
    def __init__(self, *, fail=False, alive=True):
        self.fail = fail
        self.alive = alive
        self.provisioned = []
        self.retired = []

    def provision(self, spec):
        if self.fail:
            raise RuntimeError('/secret/internal/path/boom')
        self.provisioned.append(spec)
        return ProvisionedRuntime(
            editor_upstream=f'ws://editor-{spec.workspace_id[:8]}:8080',
            collector_endpoint=f'/run/collector/{spec.workspace_id}/collect.sock',
            container_name=f'auto-editor-{spec.workspace_id[:12]}',
        )

    def retire(self, row):
        self.retired.append(row.workspace_id)

    def verify_alive(self, row):
        return self.alive


class AutoWorkspaceProvisioningTests(unittest.TestCase):
    setUpClass = fixtures.EnvironmentTests.__dict__['setUpClass']
    tearDownClass = fixtures.EnvironmentTests.__dict__['tearDownClass']
    tearDown = fixtures.EnvironmentTests.tearDown
    headers = staticmethod(fixtures.EnvironmentTests.headers)
    decode_token = staticmethod(fixtures.EnvironmentTests.decode_token)
    register = fixtures.EnvironmentTests.register
    capture = fixtures.EnvironmentTests.capture
    start = fixtures.EnvironmentTests.start
    request = fixtures.EnvironmentTests.request
    prepared = fixtures.EnvironmentTests.prepared
    preview = fixtures.EnvironmentTests.preview
    open_session = fixtures.EnvironmentTests.open_session

    def setUp(self):
        fixtures.EnvironmentTests.setUp(self)
        self.driver = FakeRuntimeDriver()
        self.socket_gw = SocketGateway({}, 'https://127.0.0.1:28448', lambda *_: True, enabled=True)
        self.synced_batches = []
        self.provisioner = WorkspaceProvisioner(
            self.driver,
            policy=ProvisioningPolicy(max_per_member=2, max_total=3),
            socket_gateway=self.socket_gw,
            gateway_sync=lambda rows: self.synced_batches.append([r.workspace_id for r in rows]),
        )
        self.sessions = SnapshotEditingSessions(self.db)
        self.runtime = WorkEnvironment(
            self.service, self.sessions, editor_gateway=True, provisioner=self.provisioner)
        from app.task_review_api import get_review_sessions, get_work_environment
        self.main.app.dependency_overrides[get_work_environment] = lambda: self.runtime
        self.main.app.dependency_overrides[get_review_sessions] = lambda: self.sessions

    def test_unbound_preparation_is_reported_without_restarting_it(self):
        req_id = str(uuid4())
        self.register()
        self.db.add(models.WorkEnvironmentOperation(
            id=str(uuid4()), request_id=req_id, member_id=self.member.id,
            team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            state='PROCESSING',
        ))
        self.db.commit()
        inspected = self.request('GET', '/environment/requests/' + req_id)
        self.assertEqual(inspected.status_code, 200, inspected.text)
        self.assertEqual(inspected.json()['initialization_binding'], 'UNBOUND')
        self.assertEqual(inspected.json()['initialization_state'], 'UNKNOWN')
        self.assertEqual(inspected.json()['state'], 'PROCESSING')
        self.assertIsNone(inspected.json()['basis_id'])
        self.assertEqual(self.driver.provisioned, [])
        refused = self.request('POST', '/environment/requests/' + req_id + '/resume-initial')
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(self.driver.provisioned, [])

    def test_resume_pre_rpc_uses_original_request_once(self):
        self.register()
        req_id = str(uuid4())
        operation = models.WorkEnvironmentOperation(
            id=str(uuid4()), request_id=req_id, member_id=self.member.id,
            team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            state='PRE_RPC',
        )
        self.db.add(operation)
        self.db.commit()
        url = '/environment/requests/' + req_id + '/resume-initial'
        first = self.request('POST', url)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()['state'], 'CONFIRMED')
        self.assertEqual(first.json()['request_id'], req_id)
        repeat = self.request('POST', url)
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(repeat.json()['basis_id'], first.json()['basis_id'])
        self.assertEqual(len(self.driver.provisioned), 1)

    def test_resume_loses_response_after_binding_and_refuses_second_dispatch(self):
        self.register()
        req_id, basis_id = str(uuid4()), str(uuid4())
        operation = models.WorkEnvironmentOperation(
            id=str(uuid4()), request_id=req_id, member_id=self.member.id,
            team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            state='PRE_RPC',
        )
        self.db.add(operation)
        self.db.commit()
        url = '/environment/requests/' + req_id + '/resume-initial'

        def lose_response(*args, initialization_request_id, before_initialize):
            self.assertEqual(initialization_request_id, req_id)
            before_initialize(basis_id, 'a' * 40)
            raise ProviderUnavailable('synthetic timeout')

        with patch.object(self.service, 'start', side_effect=lose_response) as start:
            self.assertEqual(self.request('POST', url).status_code, 503)
            self.assertEqual(self.request('POST', url).status_code, 409)
            start.assert_called_once()
        self.db.refresh(operation)
        self.assertEqual((operation.state, operation.result_basis_id), ('PROCESSING', basis_id))
        self.assertEqual(self.driver.provisioned, [])

    def test_prepare_auto_provisions_idempotently_and_hides_internal_endpoints(self):
        req_id = str(uuid4())
        r1 = self.request('POST', '/environment', {'request_id': req_id})
        self.assertEqual(r1.status_code, 200, r1.text)
        body1 = r1.json()
        self.assertEqual(body1['state'], 'CONFIRMED')
        self.assertEqual(body1['provisioning_state'], 'READY')
        self.assertTrue(body1['auto_connect_ready'])
        basis = self.db.get(models.WorkBasis, body1['basis_id'])
        self.assertEqual(body1['editor_path'], f'/code-server/{basis.workspace_id}/')
        self.assertNotIn('editor_upstream', body1)
        self.assertNotIn('collector_endpoint', body1)
        self.assertNotIn('container_name', body1)
        self.assertEqual(len(self.driver.provisioned), 1)
        spec = self.driver.provisioned[0]
        self.assertTrue(spec.read_only_root)
        self.assertEqual(spec.cap_drop, ('ALL',))
        self.assertTrue(spec.no_new_privileges)
        self.assertEqual(spec.collector_network, 'none')
        self.assertTrue(spec.collector_read_only)
        self.assertIn(basis.workspace_id, self.socket_gw.targets)

        # 同一request_idの再送および再プロビジョニング要求は冪等で、二重起動しない
        r2 = self.request('POST', '/environment', {'request_id': req_id})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(self.driver.provisioned), 1)
        r3 = self.request('POST', f'/{basis.id}/provision', {})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()['provisioning_state'], 'READY')
        self.assertEqual(len(self.driver.provisioned), 1)

        env = self.request('GET', '/environment').json()
        self.assertTrue(env['provisioning_enabled'])
        self.assertEqual(env['provisioning_state'], 'READY')
        self.assertTrue(env['auto_connect_ready'])
        self.assertEqual(env['editor_path'], f'/code-server/{basis.workspace_id}/')

    def test_provision_endpoint_rejects_client_supplied_host_or_other_member(self):
        b = self.start()
        bad = self.request('POST', f'/{b.id}/provision', {'editor_upstream': 'ws://evil.invalid:8080'})
        self.assertEqual(bad.status_code, 422)
        other = self.request('POST', f'/{b.id}/provision', {}, uid='owner')
        self.assertEqual(other.status_code, 403)

    def test_driver_failure_sanitizes_reason_and_explicit_retry_recovers(self):
        self.driver.fail = True
        r1 = self.request('POST', '/environment', {'request_id': str(uuid4())})
        self.assertEqual(r1.status_code, 200)
        body1 = r1.json()
        self.assertEqual(body1['provisioning_state'], 'FAILED')
        self.assertFalse(body1['auto_connect_ready'])
        self.assertIsNone(body1['editor_path'])
        self.assertEqual(body1['provisioning_reason'], 'PROVISIONING_UNAVAILABLE')
        self.assertNotIn('/secret/internal/path', r1.text)

        self.driver.fail = False
        r2 = self.request('POST', f"/{body1['basis_id']}/provision", {})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()['provisioning_state'], 'READY')
        self.assertTrue(r2.json()['auto_connect_ready'])

    def test_capacity_limit_blocks_excess_without_touching_existing_records(self):
        r1 = self.request('POST', '/environment', {'request_id': str(uuid4())}).json()
        b1 = self.db.get(models.WorkBasis, r1['basis_id'])
        sid1 = self.open_session(b1)
        r2 = self.request('POST', '/environment', {
            'request_id': str(uuid4()), 'previous_basis_id': b1.id, 'session_id': sid1,
        }).json()
        b2 = self.db.get(models.WorkBasis, r2['basis_id'])
        sid2 = self.open_session(b2)
        # メンバー上限=2のため3件目の自動配備はPROVISIONING_CAPACITY_EXCEEDEDで拒否される
        r3 = self.request('POST', '/environment', {
            'request_id': str(uuid4()), 'previous_basis_id': b2.id, 'session_id': sid2,
        })
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()['provisioning_state'], 'FAILED')
        self.assertEqual(r3.json()['provisioning_reason'], 'PROVISIONING_CAPACITY_EXCEEDED')
        b3 = self.db.get(models.WorkBasis, r3.json()['basis_id'])
        re_try = self.request('POST', f'/{b3.id}/provision', {})
        self.assertEqual(re_try.status_code, 409)
        self.assertEqual(re_try.json()['detail']['code'], 'PROVISIONING_CAPACITY_EXCEEDED')

    def test_retire_and_startup_reconciliation_preserve_existing_basis_and_unknown(self):
        r1 = self.request('POST', '/environment', {'request_id': str(uuid4())}).json()
        b1 = self.db.get(models.WorkBasis, r1['basis_id'])
        # 旧収集(REVIEW_REQUIRED)が紐付いていてもretireで破壊されない
        from datetime import timedelta
        permit = models.SubmissionPermit(
            id=str(uuid4()), token_digest='a' * 64, student_id=self.member.id,
            team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            editing_session_id=str(uuid4()), folder_path='assignments/task-1',
            purpose='TASK_SUBMISSION', created_at=b1.created_at, expires_at=b1.created_at + timedelta(minutes=5),
        )
        self.db.add(permit)
        self.db.flush()
        sub = models.TaskSubmission(
            id=str(uuid4()), student_id=self.member.id, team_id=self.team.id,
            project_id=self.project.id, task_id=self.task.id, request_id=str(uuid4()),
            editing_session_id=permit.editing_session_id, permit_id=permit.id,
            permit_digest=permit.token_digest, folder_path='assignments/task-1',
            state='REVIEW_REQUIRED', created_at=b1.created_at,
        )
        self.db.add(sub)
        self.db.commit()

        retired = self.provisioner.retire(self.db, b1.workspace_id)
        self.assertEqual(retired['provisioning_state'], 'RETIRED')
        self.assertNotIn(b1.workspace_id, self.socket_gw.targets)
        self.assertIsNotNone(self.db.get(models.TaskSubmission, sub.id))
        self.assertIsNotNone(self.db.get(models.WorkBasis, b1.id))

        # 途中のPROVISIONING行は再起動復旧でFAILED(PROVISIONING_INTERRUPTED)へ遷移
        b2 = self.start()
        from datetime import datetime
        now = datetime.utcnow()
        self.db.add(models.WorkWorkspaceProvisioning(
            workspace_id=b2.workspace_id, basis_id=b2.id, member_id=self.member.id,
            team_id=b2.team_id, project_id=b2.project_id, task_id=b2.task_id,
            source_generation=b2.source_generation, state='PROVISIONING',
            created_at=now, updated_at=now,
        ))
        self.db.commit()
        summary = self.provisioner.reconcile_on_startup(self.db)
        self.assertEqual(summary['failed'], 1)
        row2 = self.db.get(models.WorkWorkspaceProvisioning, b2.workspace_id, populate_existing=True)
        self.assertEqual(row2.state, 'FAILED')
        self.assertEqual(row2.failure_code, 'PROVISIONING_INTERRUPTED')

    def test_phase4_new_generation_retains_previous_workspace_and_provisions_new(self):
        r1 = self.request('POST', '/environment', {'request_id': str(uuid4())}).json()
        b1 = self.db.get(models.WorkBasis, r1['basis_id'])
        sid1 = self.open_session(b1)
        r2 = self.request('POST', '/environment', {
            'request_id': str(uuid4()), 'previous_basis_id': b1.id, 'session_id': sid1,
        }).json()
        b2 = self.db.get(models.WorkBasis, r2['basis_id'])
        self.assertNotEqual(b1.workspace_id, b2.workspace_id)
        self.assertEqual(r2['provisioning_state'], 'READY')
        self.assertEqual(r2['editor_path'], f'/code-server/{b2.workspace_id}/')
        self.assertIn(b1.workspace_id, self.socket_gw.targets)
        self.assertIn(b2.workspace_id, self.socket_gw.targets)
        # 方式Cでは旧環境・旧セッションも保持される
        self.assertEqual(self.db.get(models.WorkBasis, b1.id).state, 'ACTIVE')
        self.assertIsNone(self.db.get(models.WorkEditingSession, sid1).revoked_at)

    def test_denied_provisioner_is_fail_closed_and_upstream_validation_rejects_external(self):
        denied = DeniedProvisioner()
        with self.assertRaises(ProviderUnavailable):
            denied.provision(self.db, self.member, self.start())
        for bad in ('https://evil.invalid', 'ws://user:pass@editor:8080', 'ws://editor/path', 'ws://evil host:8080'):
            with self.assertRaises(ProviderUnavailable):
                validate_internal_upstream(bad)

    def test_dynamic_socket_gateway_and_nginx_rendering(self):
        ws_a = str(uuid4())
        ws_b = str(uuid4())
        gw = SocketGateway({}, 'https://127.0.0.1:28448', lambda *_: True, enabled=True,
                           target_resolver=lambda w: f'ws://dyn-{w[:8]}:8080' if w == ws_b else None)
        gw.register_target(ws_a, 'ws://dyn-a:8080')
        self.assertEqual(gw.resolve_target(ws_a), 'ws://dyn-a:8080')
        self.assertEqual(gw.resolve_target(ws_b), f'ws://dyn-{ws_b[:8]}:8080')
        gw.retire_target(ws_a)
        self.assertIsNone(gw.resolve_target(ws_a))

        labs_dir = Path(__file__).parents[2] / 'labs' / 'team-development'
        sys.path.insert(0, str(labs_dir))
        try:
            from render_gateway import render_dynamic
            tpl = (labs_dir / 'nginx.conf.template').read_text(encoding='utf-8')
            conf = render_dynamic(tpl, [(ws_a, 'editor-a:8080'), (ws_b, 'editor-b:8080')])
            for workspace, host in ((ws_a, 'editor-a'), (ws_b, 'editor-b')):
                pool = 'editor_' + workspace.replace('-', '')
                self.assertIn(f'upstream {pool} {{\n    zone {pool} 64k;\n'
                              f'    resolver 127.0.0.11 valid=5s ipv6=off;\n'
                              f'    server {host}:8080 resolve;', conf)
                self.assertIn(f'proxy_pass http://{pool}/;', conf)
                self.assertNotIn(f'proxy_pass http://{host}:8080', conf)
            self.assertIn(f'location /code-server/{ws_a}/', conf)
            self.assertIn(f'location /code-server/{ws_b}/', conf)
            self.assertIn('proxy_set_header X-Editor-Auth-Request "1";', conf)
            self.assertIn('proxy_set_header X-Editor-Lease-Probe "";', conf)
            with self.assertRaises(ValueError):
                render_dynamic(tpl, [(ws_a, 'bad host; return 200')])
        finally:
            sys.path.pop(0)

    def test_migration_014_sql_is_idempotent_syntax(self):
        sql = (Path(__file__).parents[1] / 'migrations' / '014_auto_workspace_provisioning.sql').read_text(encoding='utf-8')
        self.assertIn('CREATE TABLE IF NOT EXISTS work_workspace_provisionings', sql)
        self.assertIn('CREATE INDEX IF NOT EXISTS ix_work_workspace_provisionings_member_state', sql)
        self.assertIn("CHECK (state IN ('PROVISIONING', 'READY', 'FAILED', 'RETIRED'))", sql)

    def test_provisioner_hmac_rpc_and_docker_executor_enforce_security_boundaries(self):
        import json
        import secrets
        import tempfile
        from app.provisioner_rpc import (
            ProvisionerAuthorizationVerifier,
            ProvisionerRPCServer,
            RemoteProvisionerDriver,
        )
        from app.provisioner_runtime import DockerRuntimeExecutor
        from app.submission_rpc import RPCKeys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_id = str(uuid4())
            basis_id = str(uuid4())
            ws_dir = root / 'workspaces' / ('w-' + ws_id)
            ws_dir.mkdir(parents=True)
            rt_dir = root / 'runtime'
            rt_dir.mkdir()
            labs_dir = Path(__file__).parents[2] / 'labs' / 'team-development'
            routes_file = root / 'routes.json'
            nginx_conf = root / 'nginx.conf'

            commands = []

            def fake_runner(cmd, **kwargs):
                commands.append(cmd)
                if cmd[1] == 'inspect':
                    return type('R', (), {'returncode': 1, 'stdout': '', 'stderr': ''})()
                return type('R', (), {'returncode': 0, 'stdout': 'true\n', 'stderr': ''})()

            sys.path.insert(0, str(labs_dir))
            try:
                executor = DockerRuntimeExecutor({
                    'container_prefix': 'p1-auto',
                    'docker_network': 'phase1-e2e-net',
                    'editor_image': 'codercom/code-server:4.145.2',
                    'workspaces_root': str(root / 'workspaces'),
                    'runtime_root': str(rt_dir),
                    'routes_json_out': str(routes_file),
                    'nginx_template_path': str(labs_dir / 'nginx.conf.template'),
                    'nginx_conf_out': str(nginx_conf),
                    'gateway_container': 'phase1-e2e-gateway',
                    'member_uids': {'2': 2002},
                    'collector_image': 'collector-fixed',
                    'collector_root': str(root/'collectors'),
                    'default_collector_keys_dir': str(root/'keys'),
                    'default_task_folder_template': 'assignments/task-{task_id}',
                    'readiness_client_container': 'phase1-e2e-backend',
                    'editor_auth_mode': 'none',
                }, runner=fake_runner)
                # Dockerそのものが合成の設定生成試験。readinessの実HTTP/UDSは専用結合試験へ分離する。
                executor._await_readiness=lambda request,runtime:commands.append(['fixture-readiness',executor._binding(request)])

                keys = RPCKeys(secrets.token_bytes(32), secrets.token_bytes(32))
                auth_key = secrets.token_bytes(32)
                server = ProvisionerRPCServer(keys, ProvisionerAuthorizationVerifier(auth_key), executor)

                class InMemoryTransport:
                    def exchange(self, frame):
                        return server.handle(frame)

                driver = RemoteProvisionerDriver(keys, InMemoryTransport(), auth_key)
                spec = self.provisioner._build_spec(
                    models.WorkBasis(
                        id=basis_id, member_id=2, team_id=1, project_id=1, task_id=1,
                        workspace_id=ws_id, source_generation=1, folder_path='assignments/task-1',
                        binding_version='b', base_commit='a' * 40, policy_version=1,
                        created_at=self.member.created_at, state='ACTIVE',
                    )
                )
                rt = driver.provision(spec)
                self.assertEqual(rt.editor_upstream, f'ws://auto-ed-{ws_id[:8]}:8080')
                self.assertEqual(rt.container_name, f'p1-auto-editor-{ws_id[:12]}')

                run_cmd = next(c for c in commands if c[1] == 'run')
                self.assertIn('team-editor-standard:4.145.2-r1', run_cmd)
                self.assertNotIn('codercom/code-server:4.145.2', run_cmd)
                self.assertEqual(run_cmd[run_cmd.index('--memory') + 1], f'{spec.editor_memory_mb}m')
                self.assertEqual(run_cmd[run_cmd.index('--pids-limit') + 1], str(spec.editor_pids_limit))
                self.assertIn('--read-only', run_cmd)
                self.assertIn('--cap-drop', run_cmd)
                self.assertIn('ALL', run_cmd)
                self.assertIn('no-new-privileges:true', run_cmd)
                self.assertIn('2002:2002', run_cmd)
                self.assertTrue(any(c[:3] == ['docker', 'exec', 'phase1-e2e-gateway'] for c in commands))
                self.assertTrue(any(c[:4] == ['docker', 'kill', '-s', 'HUP'] for c in commands))
                self.assertEqual(json.loads(routes_file.read_text(encoding='utf-8'))[ws_id], rt.editor_upstream)
                self.assertIn(f'location /code-server/{ws_id}/', nginx_conf.read_text(encoding='utf-8'))

                # 改ざんされたHMAC鍵での要求は拒否される
                bad_driver = RemoteProvisionerDriver(keys, InMemoryTransport(), secrets.token_bytes(32))
                with self.assertRaises(ProviderUnavailable):
                    bad_driver.provision(spec)

                # retireはdocker stopのみ実行し、workspaceディレクトリを保持する
                driver.retire(type('Row', (), {
                    'workspace_id': ws_id, 'basis_id': basis_id, 'member_id': 2,
                    'team_id': 1, 'project_id': 1, 'task_id': 1, 'source_generation': 1,
                })())
                self.assertTrue(any(c[:2] == ['docker', 'stop'] for c in commands))
                self.assertTrue(ws_dir.exists())
            finally:
                sys.path.pop(0)

    def test_slow_initial_provisioning_stays_in_progress_and_recovers_to_ready(self):
        from datetime import datetime, timedelta
        from app.submission_provider import ProvisionerTimeout
        t = [datetime(2026, 12, 6, 8, 0, 0)]
        self.provisioner.clock = lambda: t[0]
        alive = [False]
        orig_provision = self.driver.provision

        def slow_timeout_once(spec):
            if not alive[0]:
                t[0] = t[0] + timedelta(seconds=35)
                raise ProvisionerTimeout('Provisioner RPC timed out')
            return orig_provision(spec)

        self.driver.provision = slow_timeout_once
        self.driver.verify_alive = lambda row: alive[0]

        r = self.request('POST', '/environment', {'request_id': str(uuid4())}).json()
        self.assertEqual(r['state'], 'CONFIRMED')
        self.assertEqual(r['provisioning_state'], 'PROVISIONING')
        self.assertFalse(r['auto_connect_ready'])

        # 起動継続中はPROVISIONINGのまま
        b = self.db.get(models.WorkBasis, r['basis_id'])
        st1 = self.provisioner.status_for_basis(self.db, b, gateway_enabled=True)
        self.assertEqual(st1['provisioning_state'], 'PROVISIONING')

        # コンテナ起動完了後はstatus確認で自動的にREADYへ回復
        alive[0] = True
        st2 = self.provisioner.status_for_basis(self.db, b, gateway_enabled=True)
        self.assertEqual(st2['provisioning_state'], 'READY')
        self.assertTrue(st2['auto_connect_ready'])
        self.assertEqual(st2['editor_path'], f'/code-server/{b.workspace_id}/')

    def test_stuck_provisioning_times_out_to_failed_after_bound(self):
        from datetime import datetime, timedelta
        from app.submission_provider import ProvisionerTimeout
        t = [datetime(2026, 12, 6, 8, 0, 0)]
        self.provisioner.clock = lambda: t[0]
        self.driver.verify_alive = lambda row: False

        def slow_timeout(spec):
            t[0] = t[0] + timedelta(seconds=35)
            raise ProvisionerTimeout('Provisioner RPC timed out')

        self.driver.provision = slow_timeout
        r = self.request('POST', '/environment', {'request_id': str(uuid4())}).json()
        self.assertEqual(r['provisioning_state'], 'PROVISIONING')

        b = self.db.get(models.WorkBasis, r['basis_id'])
        t[0] = t[0] + timedelta(seconds=121)
        st = self.provisioner.status_for_basis(self.db, b, gateway_enabled=True)
        self.assertEqual(st['provisioning_state'], 'FAILED')
        self.assertEqual(st['provisioning_reason'], 'PROVISIONING_TIMEOUT')
        self.assertFalse(st['auto_connect_ready'])

    def test_non_timeout_provider_unavailable_fails_even_after_5_seconds(self):
        from datetime import datetime, timedelta
        t = [datetime(2026, 12, 6, 8, 0, 0)]
        self.provisioner.clock = lambda: t[0]

        def delayed_error(spec):
            t[0] = t[0] + timedelta(seconds=10)
            raise ProviderUnavailable('Provisioner rejected request')

        self.driver.provision = delayed_error
        r = self.request('POST', '/environment', {'request_id': str(uuid4())}).json()
        self.assertEqual(r['provisioning_state'], 'FAILED')
        self.assertEqual(r['provisioning_reason'], 'PROVISIONING_UNAVAILABLE')
        self.assertFalse(r['auto_connect_ready'])

    def test_dynamic_targets_workspace_rpc_and_isolation(self):
        self._resume_through_signed_initializer(lose_response=False)

    def test_resume_signed_initializer_response_loss(self):
        self._resume_through_signed_initializer(lose_response=True)

    def _resume_through_signed_initializer(self, *, lose_response):
        import secrets
        from app.workspace_rpc import (
            WorkspaceRPCServer, WorkspaceAuthorizationVerifier, WorkspaceAuthorizationIssuer, RemoteWorkspaces
        )
        from app.workspace_files import MappedWorkspaces
        from app.submission_rpc import RPCKeys
        from app.submission_scope import SubmissionTarget
        keys = RPCKeys(secrets.token_bytes(32), secrets.token_bytes(32))
        auth_key = secrets.token_bytes(32)
        base_target = SubmissionTarget(1, 1, 1, 1, 'assignments/task-1')

        class LocalJournal:
            def __init__(self): self.rows = {}
            def lookup(self, basis_id): return self.rows.get(basis_id)
            def claim(self, basis_id, fp): self.rows[basis_id] = {'fingerprint': fp, 'state': 'ACCEPTED', 'proof': None}
            def finish(self, basis_id, fp, proof=None): self.rows[basis_id] = {'fingerprint': fp, 'state': 'COMPLETE', 'proof': proof}

        class LocalRunner:
            def __init__(self):
                self.initializations = 0

            def run(self, job):
                if job['action'] == 'INITIALIZE':
                    self.initializations += 1
                    return {'proof': {'basis_id': job['basis_id'], 'target': job['target'],
                                      'base_commit': job['base_commit'], 'workspace_id': str(uuid4()), 'source_generation': 1}}
                return {'verified': True, 'unchanged': True}

        class LocalTransport:
            def __init__(self, srv):
                self.srv = srv
                self.drop = lose_response

            def exchange(self, frame, **_):
                response = self.srv.handle(frame)
                if self.drop:
                    self.drop = False
                    raise ProviderUnavailable('synthetic response loss after signed completion')
                return response

        runner = LocalRunner()
        server = WorkspaceRPCServer(
            keys, base_target, '/managed', 2001, 2001, LocalJournal(),
            WorkspaceAuthorizationVerifier(auth_key, base_target, dynamic_targets=True),
            runner=runner, dynamic_targets=True,
        )
        req_id = str(uuid4())
        self.db.add(models.WorkEnvironmentOperation(
            id=str(uuid4()), request_id=req_id, member_id=self.member.id,
            team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            state='PRE_RPC',
        ))
        self.db.commit()
        dyn_target = SubmissionTarget(self.team.id, self.project.id, self.task.id, self.member.id, 'assignments/task-1')
        adapter = RemoteWorkspaces(
            keys, LocalTransport(server), WorkspaceAuthorizationIssuer(self.db, self.member, auth_key),
            member_id=self.member.id, project_id=0, dynamic_targets=True,
        )
        mapped = MappedWorkspaces({}, dynamic_adapter=lambda m, p: adapter if m == self.member.id else None)
        self.service.workspaces = mapped
        status_url = '/environment/requests/' + req_id
        resume_url = status_url + '/resume-initial'
        first = self.request('POST', resume_url)
        self.assertEqual(first.status_code, 503 if lose_response else 200, first.text)
        status = self.request('GET', status_url)
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(status.json()['initialization_state'], 'COMPLETE')
        self.assertEqual(status.json()['request_id'], req_id)
        repeat = self.request('POST', resume_url)
        self.assertEqual(repeat.status_code, 409 if lose_response else 200, repeat.text)
        if not lose_response:
            self.assertEqual(repeat.json()['basis_id'], first.json()['basis_id'])
        self.assertEqual(runner.initializations, 1)
        self.assertEqual(len(self.driver.provisioned), 0 if lose_response else 1)
        other_target = SubmissionTarget(self.team.id, self.project.id, self.task.id, self.member.id + 999, 'assignments/task-1')
        with self.assertRaises(ProviderUnavailable):
            mapped.initialize_for_request(other_target, 'a' * 40, str(uuid4()), {'assignments/task-1/README.md': ('100644', b'hi\n')}, str(uuid4()))

    def test_denied_provisioner_status_for_basis_handles_provisioning_row_safely(self):
        from datetime import datetime
        from app.task_review_api import get_work_environment

        denied = DeniedProvisioner()
        self.assertEqual(denied.status_for_basis(self.db, None, gateway_enabled=True)['provisioning_state'], 'NOT_PROVISIONED')

        b = self.start()
        now = datetime.utcnow()
        self.db.add(models.WorkWorkspaceProvisioning(
            workspace_id=b.workspace_id,
            basis_id=b.id,
            member_id=self.member.id,
            team_id=b.team_id,
            project_id=b.project_id,
            task_id=b.task_id,
            source_generation=b.source_generation,
            state='PROVISIONING',
            created_at=now,
            updated_at=now,
        ))
        self.db.commit()

        status = denied.status_for_basis(self.db, b, gateway_enabled=True)
        self.assertEqual(status['provisioning_state'], 'PROVISIONING')
        self.assertFalse(status['auto_connect_ready'])
        self.assertIsNone(status['editor_path'])

        denied_runtime = WorkEnvironment(self.service, self.sessions, editor_gateway=True, provisioner=denied)
        self.main.app.dependency_overrides[get_work_environment] = lambda: denied_runtime
        res = self.request('GET', '/environment')
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertFalse(body['provisioning_enabled'])
        self.assertEqual(body['provisioning_state'], 'PROVISIONING')
        self.assertFalse(body['auto_connect_ready'])
        self.assertIsNone(body['editor_path'])

    def test_concurrent_provision_respects_member_and_total_capacity_limits(self):
        import tempfile
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime
        from sqlalchemy import create_engine, event
        from sqlalchemy.orm import sessionmaker

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / 'concurrent_prov.sqlite'
            engine = create_engine(
                f'sqlite:///{db_path}',
                connect_args={'check_same_thread': False, 'timeout': 30},
            )
            try:
                @event.listens_for(engine, 'connect')
                def _set_pragma(dbapi_conn, _):
                    cur = dbapi_conn.cursor()
                    cur.execute('PRAGMA busy_timeout=30000')
                    cur.close()

                models.Base.metadata.create_all(bind=engine)
                SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

                seed_db = SessionLocal()
                try:
                    u1 = models.User(firebase_uid='u1', email='u1@example.com', name='U1')
                    u2 = models.User(firebase_uid='u2', email='u2@example.com', name='U2')
                    u3 = models.User(firebase_uid='u3', email='u3@example.com', name='U3')
                    seed_db.add_all([u1, u2, u3])
                    seed_db.flush()
                    now = datetime.utcnow()
                    bases = []
                    for idx, (user, task_id) in enumerate([(u1, 1), (u1, 2), (u2, 3), (u3, 4)], 1):
                        basis = models.WorkBasis(
                            id=str(uuid4()),
                            member_id=user.id,
                            team_id=1,
                            project_id=1,
                            task_id=task_id,
                            folder_path=f'assignments/task-{task_id}',
                            binding_version='v1',
                            base_commit='a' * 40,
                            policy_version='v1',
                            workspace_id=str(uuid4()),
                            source_generation=1,
                            state='ACTIVE',
                            created_at=now,
                        )
                        seed_db.add(basis)
                        bases.append((user.id, basis.id))
                    seed_db.commit()
                finally:
                    seed_db.close()

                class SlowFakeDriver(FakeRuntimeDriver):
                    def __init__(self):
                        super().__init__()
                        self.entered = threading.Event()
                        self.release = threading.Event()

                    def provision(self, spec):
                        self.entered.set()
                        self.release.wait(timeout=5)
                        return super().provision(spec)

                # 1. メンバー別上限 (max_per_member=1, max_total=3): 同一メンバーへの同時要求は1件のみ許可
                driver = SlowFakeDriver()
                # The fixture retains four independent workspaces while racing for three active slots.
                prov = WorkspaceProvisioner(driver, policy=ProvisioningPolicy(max_per_member=1, max_total=3, max_retained=4))

                def run_one(uid, bid, wait_for_first=False):
                    if wait_for_first:
                        self.assertTrue(driver.entered.wait(timeout=5))
                    s = SessionLocal()
                    try:
                        actor = s.get(models.User, uid)
                        basis = s.get(models.WorkBasis, bid)
                        try:
                            res = prov.provision(s, actor, basis)
                            return ('OK', res['provisioning_state'])
                        except TaskReviewError as exc:
                            return ('ERR', exc.code)
                    finally:
                        s.close()

                with ThreadPoolExecutor(max_workers=2) as pool:
                    f1 = pool.submit(run_one, bases[0][0], bases[0][1], False)
                    f2 = pool.submit(run_one, bases[1][0], bases[1][1], True)
                    r2 = f2.result(timeout=10)
                    driver.release.set()
                    r1 = f1.result(timeout=10)

                self.assertEqual(r1, ('OK', 'READY'))
                self.assertEqual(r2, ('ERR', 'PROVISIONING_CAPACITY_EXCEEDED'))

                # 2. 全体上限 (max_per_member=3, max_total=4): 別メンバーでも残り1枠を同時要求したら1件のみ許可
                driver2 = SlowFakeDriver()
                # Two more bases are seeded below, without taking additional active slots.
                prov2 = WorkspaceProvisioner(driver2, policy=ProvisioningPolicy(max_per_member=3, max_total=4, max_retained=6))
                driver2.release.set()

                def run_prov2(uid, bid):
                    s = SessionLocal()
                    try:
                        actor = s.get(models.User, uid)
                        basis = s.get(models.WorkBasis, bid)
                        try:
                            res = prov2.provision(s, actor, basis)
                            return ('OK', res['provisioning_state'])
                        except TaskReviewError as exc:
                            return ('ERR', exc.code)
                    finally:
                        s.close()

                with ThreadPoolExecutor(max_workers=2) as pool:
                    f3 = pool.submit(run_prov2, bases[2][0], bases[2][1])
                    f4 = pool.submit(run_prov2, bases[3][0], bases[3][1])
                    self.assertEqual(f3.result(timeout=10), ('OK', 'READY'))
                    self.assertEqual(f4.result(timeout=10), ('OK', 'READY'))

                check_db = SessionLocal()
                try:
                    active_count = check_db.query(models.WorkWorkspaceProvisioning).filter(
                        models.WorkWorkspaceProvisioning.state.in_(('PROVISIONING', 'READY'))
                    ).count()
                    self.assertEqual(active_count, 3)

                    b_u2_2 = models.WorkBasis(
                        id=str(uuid4()), member_id=bases[2][0], team_id=1, project_id=1, task_id=5,
                        folder_path='assignments/task-5', binding_version='v1', base_commit='b' * 40,
                        policy_version='v1', workspace_id=str(uuid4()),
                        source_generation=1, state='ACTIVE', created_at=datetime.utcnow(),
                    )
                    b_u3_2 = models.WorkBasis(
                        id=str(uuid4()), member_id=bases[3][0], team_id=1, project_id=1, task_id=6,
                        folder_path='assignments/task-6', binding_version='v1', base_commit='c' * 40,
                        policy_version='v1', workspace_id=str(uuid4()),
                        source_generation=1, state='ACTIVE', created_at=datetime.utcnow(),
                    )
                    check_db.add_all([b_u2_2, b_u3_2])
                    check_db.commit()
                    b5_id, b6_id = b_u2_2.id, b_u3_2.id
                finally:
                    check_db.close()

                with ThreadPoolExecutor(max_workers=2) as pool:
                    fa = pool.submit(run_prov2, bases[2][0], b5_id)
                    fb = pool.submit(run_prov2, bases[3][0], b6_id)
                    results = sorted([fa.result(timeout=10), fb.result(timeout=10)])

                self.assertEqual(results, [('ERR', 'PROVISIONING_CAPACITY_EXCEEDED'), ('OK', 'READY')])
                verify_db = SessionLocal()
                try:
                    total_active = verify_db.query(models.WorkWorkspaceProvisioning).filter(
                        models.WorkWorkspaceProvisioning.state.in_(('PROVISIONING', 'READY'))
                    ).count()
                    self.assertEqual(total_active, 4)
                finally:
                    verify_db.close()
            finally:
                engine.dispose()

    def test_owner_and_member_task_creation_auto_registers_target_and_enables_provisioning(self):
        # 1. オーナーによるタスク作成（作成時点ではターゲット未登録・スケジュール変更可能）と準備時の自動登録
        owner_res = self.client.post(
            f'/api/teams/{self.team.id}/tasks',
            headers=self.headers('owner'),
            json={'title': 'Owner Task', 'project_id': self.project.id, 'assignee_id': self.member.id},
        )
        self.assertEqual(owner_res.status_code, 200, owner_res.text)
        owner_task_id = owner_res.json()['id']
        self.assertIsNone(self.db.get(models.TaskSubmissionTarget, owner_task_id))

        # 2. 一般メンバーによるタスク作成
        member_res = self.client.post(
            f'/api/teams/{self.team.id}/tasks',
            headers=self.headers('member'),
            json={'title': 'Member Task', 'project_id': self.project.id, 'assignee_id': self.member.id},
        )
        self.assertEqual(member_res.status_code, 200, member_res.text)
        member_task_id = member_res.json()['id']
        self.assertIsNone(self.db.get(models.TaskSubmissionTarget, member_task_id))

        # 3. 一般メンバーが作成したタスクに対する自動配備導線（状態確認＋準備時にシステムが自動登録）
        st_res = self.client.get(
            f'/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{member_task_id}/work-bases/environment',
            headers=self.headers('member'),
        )
        self.assertEqual(st_res.status_code, 200, st_res.text)
        self.assertEqual(st_res.json()['provisioning_state'], 'NOT_PROVISIONED')

        env_res = self.client.post(
            f'/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{member_task_id}/work-bases/environment',
            headers=self.headers('member'),
            json={'request_id': str(uuid4())},
        )
        self.assertEqual(env_res.status_code, 200, env_res.text)
        env_body = env_res.json()
        self.assertEqual(env_body['state'], 'CONFIRMED')
        self.assertEqual(env_body['provisioning_state'], 'READY')
        self.assertTrue(env_body['auto_connect_ready'])

        member_target = self.db.get(models.TaskSubmissionTarget, member_task_id)
        self.assertIsNotNone(member_target)
        self.assertEqual(member_target.folder_path, f'assignments/task-{member_task_id}')
        self.assertEqual(member_target.registered_by, self.member.id)

        # 4. オーナー作成タスクもメンバーがそのまま自動配備可能
        owner_env = self.client.post(
            f'/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{owner_task_id}/work-bases/environment',
            headers=self.headers('member'),
            json={'request_id': str(uuid4())},
        )
        self.assertEqual(owner_env.status_code, 200, owner_env.text)
        self.assertIsNotNone(self.db.get(models.TaskSubmissionTarget, owner_task_id))

    def test_manual_target_api_rejects_member_and_system_target_enforces_scope_and_atomicity(self):
        from unittest.mock import patch
        from app.submission_scope import TargetConflict, TargetForbidden, TargetInvalid
        from app.submission_targets import register_submission_target, register_system_submission_target

        # 1. 一般メンバーによる手動ターゲット登録の拒否（オーナー権限制限の維持）
        t_res = self.client.post(
            f'/api/teams/{self.team.id}/tasks',
            headers=self.headers('member'),
            json={'title': 'Manual Target Check', 'project_id': self.project.id, 'assignee_id': self.member.id},
        )
        self.assertEqual(t_res.status_code, 200, t_res.text)
        tid = t_res.json()['id']
        with self.assertRaises(TargetForbidden):
            register_submission_target(
                self.db, self.member, team_id=self.team.id, project_id=self.project.id,
                task_id=tid, student_id=self.member.id, folder_path='assignments/custom',
            )

        # 2. チーム外ユーザーによるタスク作成・ターゲット登録の拒否
        out_task = self.client.post(
            f'/api/teams/{self.team.id}/tasks',
            headers=self.headers('outsider'),
            json={'title': 'Outsider Task', 'project_id': self.project.id, 'assignee_id': self.member.id},
        )
        self.assertEqual(out_task.status_code, 403)
        with self.assertRaises(TargetForbidden):
            register_submission_target(
                self.db, self.outsider, team_id=self.team.id, project_id=self.project.id,
                task_id=tid, student_id=self.member.id, folder_path='assignments/outsider',
            )
        with self.assertRaises(TargetForbidden):
            register_system_submission_target(
                self.db, actor=self.outsider, team_id=self.team.id,
                project_id=self.project.id, task_id=tid, student_id=self.member.id,
            )

        # 3. 他プロジェクト・他チームの不正な関連付けの拒否
        other_proj = models.Project(name='Other Team Project', team_id=self.other_team.id, created_by=self.outsider.id)
        self.db.add(other_proj)
        self.db.commit()
        cross_res = self.client.post(
            f'/api/teams/{self.team.id}/tasks',
            headers=self.headers('owner'),
            json={'title': 'Cross Project', 'project_id': other_proj.id, 'assignee_id': self.member.id},
        )
        self.assertIn(cross_res.status_code, (400, 403, 404))
        with self.assertRaises(TargetInvalid):
            register_system_submission_target(
                self.db, actor=self.owner, team_id=self.team.id,
                project_id=other_proj.id, task_id=tid, student_id=self.member.id,
            )

        # 4. 登録競合・失敗時のトランザクション整合性（HTTP 500にせずロールバックし、operation/basisを残さない）
        req_id = str(uuid4())
        with patch('app.submission_targets.register_system_submission_target', side_effect=TargetConflict('conflict')):
            conflict_res = self.client.post(
                f'/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{tid}/work-bases/environment',
                headers=self.headers('member'),
                json={'request_id': req_id},
            )
        self.assertEqual(conflict_res.status_code, 409, conflict_res.text)
        self.assertIsNone(self.db.query(models.WorkEnvironmentOperation).filter_by(request_id=req_id).first())

        # 5. プロジェクト未設定タスク (task.project_id is None) への不正な自動登録の拒否と証跡不残留
        no_proj_res = self.client.post(
            f'/api/teams/{self.team.id}/tasks',
            headers=self.headers('member'),
            json={'title': 'No Project Task', 'project_id': None, 'assignee_id': self.member.id},
        )
        self.assertEqual(no_proj_res.status_code, 200, no_proj_res.text)
        no_proj_tid = no_proj_res.json()['id']
        with self.assertRaises(TargetInvalid):
            register_system_submission_target(
                self.db, actor=self.member, team_id=self.team.id,
                project_id=self.project.id, task_id=no_proj_tid, student_id=self.member.id,
            )
        no_proj_req_id = str(uuid4())
        prep_no_proj = self.client.post(
            f'/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{no_proj_tid}/work-bases/environment',
            headers=self.headers('member'),
            json={'request_id': no_proj_req_id},
        )
        self.assertEqual(prep_no_proj.status_code, 404, prep_no_proj.text)
        self.assertIsNone(self.db.get(models.TaskSubmissionTarget, no_proj_tid))
        self.assertIsNone(self.db.query(models.WorkBasis).filter_by(task_id=no_proj_tid).first())
        self.assertIsNone(self.db.query(models.WorkEnvironmentOperation).filter_by(request_id=no_proj_req_id).first())
