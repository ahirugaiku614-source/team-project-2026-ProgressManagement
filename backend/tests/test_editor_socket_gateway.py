"""実通信なしの継続接続・失効契約。code-server互換性やLinuxの実証ではない。"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime,timedelta
from pathlib import Path
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from app.editor_socket_gateway import BROWSER_MESSAGE_LIMIT,FixedLeaseCheck,SocketGateway
from app import models
from app.submissions import token_digest
from app.synthetic_auth import SyntheticAuth,password_record
from app.synthetic_application import bound_sessions
from app.task_review_api import get_gateway_environment
from app.work_environment import WorkEnvironment

WORKSPACE='11111111-1111-4111-8111-111111111111'


class Client:
    def __init__(self):
        self.headers={'origin':'https://team.example'}
        self.cookies={'work_editor_'+WORKSPACE:'x'*43};self.scope={'subprotocols':[]}
        self.accepted=False;self.closed=[]
    async def accept(self,**kwargs):self.accepted=True
    async def close(self,code):self.closed.append(code)
    async def receive(self):await asyncio.Event().wait()
    async def send_text(self,value):pass
    async def send_bytes(self,value):pass


class SocketGatewayTests(unittest.IsolatedAsyncioTestCase):
    def gateway(self,check,**options):
        self.connected=[]
        self.forwarded=[]
        @asynccontextmanager
        async def connect(endpoint,**kwargs):
            self.connected.append((endpoint,kwargs))
            class Upstream:
                subprotocol=None
                def __aiter__(self):return self
                async def __anext__(self):await asyncio.Event().wait()
                async def send(inner,value):self.forwarded.append(value)
            yield Upstream()
        return SocketGateway({WORKSPACE:'ws://member-a:8080'},'https://team.example',check,
                             enabled=True,connector=connect,interval=0.01,**options)

    async def test_browser_message_limits_and_upstream_queue(self):
        from unittest.mock import AsyncMock
        self.assertEqual(BROWSER_MESSAGE_LIMIT, 2 * 1024 * 1024)
        for value, allowed in [(bytes(1070979), True), (bytes(1290301), True),
                               (bytes(BROWSER_MESSAGE_LIMIT), True),
                               (bytes(BROWSER_MESSAGE_LIMIT+1), False),
                               ('界' * (BROWSER_MESSAGE_LIMIT//3 + 1), False)]:
            with self.subTest(size=len(value), allowed=allowed):
                gateway=self.gateway(lambda *_:True)
                client=Client()
                key='text' if isinstance(value,str) else 'bytes'
                client.receive=AsyncMock(side_effect=[{'type':'websocket.receive',key:value},
                                                      {'type':'websocket.disconnect'}])
                await asyncio.wait_for(gateway.proxy(client,WORKSPACE,'socket'),1)
                self.assertEqual(len(self.forwarded), int(allowed))
                if allowed:self.assertIs(self.forwarded[0],value)
                else:self.assertIn(1008,client.closed)
                self.assertEqual(self.connected[0][1]['max_size'],1024*1024)
                self.assertEqual(self.connected[0][1]['max_queue'],8)

    async def test_revocation_closes_existing_connection(self):
        calls=[]
        def check(*args):calls.append(1);return len(calls)<3
        client=Client();await asyncio.wait_for(self.gateway(check).proxy(client,WORKSPACE,'socket'),1)
        self.assertTrue(client.accepted);self.assertIn(1008,client.closed)
        self.assertNotIn('Cookie',self.connected[0][1]['additional_headers'])
        self.assertEqual(self.connected[0][1]['open_timeout'],10)

    async def test_revocation_during_handshake_never_accepts_browser(self):
        # 上流接続まで認可が有効でも、握手後の再検査で失効を必ず拒否する。
        calls=[]
        def check(*args):calls.append(1);return len(calls)==1
        client=Client();await self.gateway(check).proxy(client,WORKSPACE,'socket')
        self.assertFalse(client.accepted);self.assertEqual(len(self.connected),1)
        self.assertIn(1008,client.closed)

    async def test_expired_or_unauthorized_never_connects(self):
        client=Client();await self.gateway(lambda *_:False).proxy(client,WORKSPACE,'socket')
        self.assertFalse(client.accepted);self.assertEqual(self.connected,[])

    async def test_other_workspace_never_connects(self):
        client=Client();await self.gateway(lambda *_:True).proxy(client,'22222222-2222-4222-8222-222222222222','socket')
        self.assertFalse(client.accepted);self.assertEqual(self.connected,[])

    async def test_wrong_origin_never_connects(self):
        client=Client();client.headers['origin']='https://other.example'
        await self.gateway(lambda *_:True).proxy(client,WORKSPACE,'socket');self.assertEqual(self.connected,[])

    async def test_authorization_failure_during_connection_closes(self):
        calls=[]
        def check(*args):
            calls.append(1)
            if len(calls)>2:raise RuntimeError('synthetic outage')
            return True
        client=Client();await asyncio.wait_for(self.gateway(check).proxy(client,WORKSPACE,'socket'),1)
        self.assertTrue(client.accepted);self.assertIn(1008,client.closed)

    async def test_disabled_never_connects(self):
        client=Client();gateway=self.gateway(lambda *_:True);gateway.enabled=False
        await gateway.proxy(client,WORKSPACE,'socket');self.assertEqual(self.connected,[])

    async def test_invalid_path_never_connects(self):
        client=Client();await self.gateway(lambda *_:True).proxy(client,WORKSPACE,'../other')
        self.assertEqual(self.connected,[])

    async def test_no_cookie_never_connects(self):
        client=Client();client.cookies={};await self.gateway(lambda *_:True).proxy(client,WORKSPACE,'socket')
        self.assertEqual(self.connected,[])

    async def test_revocation_closes_browser_before_slow_upstream_cleanup(self):
        # 上流の後処理を意図的に停止しても、ブラウザーへの失効通知は先に行う。
        # 認可成功をmock固定せず、3回目の検査で拒否する既存監視経路を通す。
        release=asyncio.Event();closed=asyncio.Event();calls=[]
        class ObservedClient(Client):
            async def close(self,code):
                await super().close(code);closed.set()
        @asynccontextmanager
        async def connector(*args,**kwargs):
            class Upstream:
                subprotocol=None
                def __aiter__(self):return self
                async def __anext__(self):await asyncio.Event().wait()
                async def send(self,value):pass
            try:yield Upstream()
            finally:await release.wait()
        def check(*args):calls.append(1);return len(calls)<3
        gateway=self.gateway(check);gateway.connector=connector
        client=ObservedClient();task=asyncio.create_task(gateway.proxy(client,WORKSPACE,'socket'))
        try:
            await asyncio.wait_for(closed.wait(),.5)
            self.assertTrue(client.accepted);self.assertIn(1008,client.closed)
            self.assertFalse(release.is_set())
        finally:
            release.set();await asyncio.wait_for(task,1)

    async def test_late_success_does_not_extend_start_anchored_authorization(self):
        late_finished=threading.Event();started_at=[];finished_at=[]
        def check(*args):
            started_at.append(time.monotonic())
            time.sleep(0.12)
            finished_at.append(time.monotonic())
            late_finished.set()
            return True
        with patch('app.editor_socket_gateway.AUTH_LEASE_SECONDS',0.05):
            grant=await self.gateway(check).authorization_probe(WORKSPACE,'x'*43)
        self.assertIsNone(grant)
        self.assertTrue(await asyncio.to_thread(late_finished.wait,0.5))
        self.assertGreater(finished_at[0]-started_at[0],0.05)

    async def test_authorization_check_concurrency_is_bounded(self):
        lock=threading.Lock();active=0;maximum=0;started=threading.Event();release=threading.Event()
        def check(*args):
            nonlocal active,maximum
            with lock:
                active+=1;maximum=max(maximum,active)
            started.set();release.wait(1)
            with lock:active-=1
            return True
        gateways=[self.gateway(check) for _ in range(12)]
        checks=asyncio.gather(*(gateway.authorization_probe(WORKSPACE,'x'*43) for gateway in gateways))
        self.assertTrue(await asyncio.to_thread(started.wait,0.5))
        await asyncio.sleep(0.02);release.set()
        grants=await checks
        self.assertEqual(sum(grant is not None for grant in grants),8)
        self.assertLessEqual(maximum,8)

    async def test_outer_authorization_deadline_is_one_second(self):
        finished=threading.Event()
        def delayed(*args):
            time.sleep(1.2);finished.set();return True
        started=time.monotonic()
        result=await self.gateway(delayed).authorization_probe(WORKSPACE,'x'*43)
        elapsed=time.monotonic()-started
        self.assertIsNone(result);self.assertLess(elapsed,1.5)
        self.assertTrue(await asyncio.to_thread(finished.wait,0.5))

    async def test_event_loop_stall_cannot_accept_success_after_outer_deadline(self):
        wait_for=asyncio.wait_for
        async def delayed_resume(future,timeout):
            result=await wait_for(future,timeout=timeout)
            time.sleep(0.12)
            return result
        with patch('app.editor_socket_gateway.AUTH_CHECK_TIMEOUT',0.05), \
             patch('app.editor_socket_gateway.AUTH_LEASE_SECONDS',0.5), \
             patch('app.editor_socket_gateway.asyncio.wait_for',delayed_resume):
            grant=await self.gateway(lambda *_:True).authorization_probe(WORKSPACE,'x'*43)
        self.assertIsNone(grant)

    async def test_revocation_to_client_close_stays_inside_three_second_budget(self):
        revocation=[None]
        class ObservedClient(Client):
            def __init__(self):super().__init__();self.closed_at=None
            async def close(self,code):
                await super().close(code);self.closed_at=time.monotonic()
        calls=[]
        def check(*args):
            calls.append(1)
            if len(calls)==2:
                revocation[0]=time.monotonic()
                return True
            return len(calls)<3
        client=ObservedClient()
        await asyncio.wait_for(self.gateway(check).proxy(client,WORKSPACE,'socket'),1)
        self.assertIsNotNone(revocation[0]);self.assertIsNotNone(client.closed_at)
        self.assertLessEqual(client.closed_at-revocation[0],3.0)

    async def test_fixed_lease_check_keeps_http_timeout_at_700ms(self):
        class Response:
            status=204
            def __enter__(self):return self
            def __exit__(self,*args):return False
        class Opener:
            def __init__(self):self.timeout=None
            def open(self,request,timeout):self.timeout=timeout;return Response()
        check=FixedLeaseCheck('http://manager');opener=Opener();check.opener=opener
        self.assertTrue(check(WORKSPACE,'work_editor_'+WORKSPACE+'='+'x'*43))
        self.assertEqual(opener.timeout,0.7)

    async def test_upstream_handshake_concurrency_is_bounded(self):
        started=asyncio.Event();release=asyncio.Event();connected=[]
        @asynccontextmanager
        async def connector(endpoint,**kwargs):
            connected.append(endpoint);started.set();await release.wait()
            class Upstream:
                subprotocol=None
                def __aiter__(self):return self
                async def __anext__(self):await asyncio.Event().wait()
                async def send(self,value):pass
            yield Upstream()
        class DisconnectingClient(Client):
            async def receive(self):return {'type':'websocket.disconnect'}
        first_client=DisconnectingClient();second_client=Client()
        gateway=self.gateway(lambda *_:True);gateway.connector=connector
        with patch('app.editor_socket_gateway.MAX_UPSTREAM_HANDSHAKES',1):
            first=asyncio.create_task(gateway.proxy(first_client,WORKSPACE,'socket'))
            await asyncio.wait_for(started.wait(),0.5)
            await asyncio.wait_for(gateway.proxy(second_client,WORKSPACE,'socket'),0.5)
            self.assertEqual(len(connected),1)
            self.assertIn(1013,second_client.closed)
            release.set();await asyncio.wait_for(first,1)


import test_work_environment as fixtures
from test_synthetic_auth import guard


class LiveGateContractTests(unittest.IsolatedAsyncioTestCase):
    """製品FastAPIのcookie検証・DB失効と接続監視を結合する。実ネットワークなし。"""
    setUpClass=fixtures.EnvironmentTests.__dict__['setUpClass']
    tearDownClass=fixtures.EnvironmentTests.__dict__['tearDownClass']
    tearDown=fixtures.EnvironmentTests.tearDown
    headers=staticmethod(fixtures.EnvironmentTests.headers)
    decode_token=staticmethod(fixtures.EnvironmentTests.decode_token)
    register=fixtures.EnvironmentTests.register
    capture=fixtures.EnvironmentTests.capture
    start=fixtures.EnvironmentTests.start
    request=fixtures.EnvironmentTests.request
    prepared=fixtures.EnvironmentTests.prepared
    preview=fixtures.EnvironmentTests.preview
    open_session=fixtures.EnvironmentTests.open_session
    def setUp(self):fixtures.EnvironmentTests.setUp(self)

    async def test_database_revocation_disconnects_existing_socket(self):
        b=self.start();sid=self.open_session(b)
        response=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        name='work_editor_'+b.workspace_id;token=response.cookies[name];calls=[]
        def check(workspace,cookie):
            response=self.client.get('/api/editor-gateway/'+workspace,headers={'Cookie':cookie})
            calls.append(response.status_code)
            if len(calls)==2:
                self.db.get(models.WorkEditingSession,sid).revoked_at=datetime.utcnow();self.db.commit()
            return response.status_code==204
        @asynccontextmanager
        async def connector(*args,**kwargs):
            class Upstream:
                subprotocol=None
                def __aiter__(self):return self
                async def __anext__(self):await asyncio.Event().wait()
                async def send(self,value):pass
            yield Upstream()
        gateway=SocketGateway({b.workspace_id:'ws://member-a:8080'},'https://team.example',check,
            enabled=True,connector=connector,interval=0.01)
        client=Client();client.cookies={name:token}
        await asyncio.wait_for(gateway.proxy(client,b.workspace_id,'socket'),3)
        self.assertTrue(client.accepted);self.assertIn(1008,client.closed)
        self.assertEqual(calls[:2],[204,204]);self.assertNotEqual(calls[-1],204)


class SyntheticLoginGateContractTests(unittest.IsolatedAsyncioTestCase):
    """合成ログアウト後も、既存socketのlease更新を拒否する。"""
    setUpClass=fixtures.EnvironmentTests.__dict__['setUpClass']
    tearDownClass=fixtures.EnvironmentTests.__dict__['tearDownClass']
    tearDown=fixtures.EnvironmentTests.tearDown
    headers=staticmethod(fixtures.EnvironmentTests.headers)
    decode_token=staticmethod(fixtures.EnvironmentTests.decode_token)
    register=fixtures.EnvironmentTests.register
    capture=fixtures.EnvironmentTests.capture
    start=fixtures.EnvironmentTests.start
    request=fixtures.EnvironmentTests.request
    prepared=fixtures.EnvironmentTests.prepared
    preview=fixtures.EnvironmentTests.preview

    def setUp(self):
        fixtures.EnvironmentTests.setUp(self)
        basis=self.start()
        self.member.firebase_uid='stage10-synthetic-a'
        self.member.email='a@example.com'
        self.db.commit()
        accounts={
            label:{
                'firebase_uid':'stage10-synthetic-'+label.lower(),
                'email':label.lower()+'@example.com',
                'name':'合成'+label,
                **password_record('synthetic-gateway-'+label+'-password-123'),
            } for label in ('A','B')
        }
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.auth=SyntheticAuth.provision(Path(directory.name)/'auth.sqlite',accounts,guard=guard)
        self.login_token=self.auth.login('A','synthetic-gateway-A-password-123')['token']
        self.sessions=bound_sessions(self.db,self.auth,self.auth.digest(self.login_token))
        self.runtime=WorkEnvironment(self.service,self.sessions,editor_gateway=True)
        self.main.app.dependency_overrides[get_gateway_environment]=lambda:self.runtime
        self.basis=basis
        self.session_id=self.sessions.open(self.member,basis)['session_id']
        self.cookie_token=secrets.token_urlsafe(32)
        self.db.add(models.WorkEditorAccess(
            token_digest=token_digest(self.cookie_token),
            session_id=self.session_id,
            workspace_id=basis.workspace_id,
            expires_at=datetime.utcnow()+timedelta(seconds=60),
        ))
        self.db.commit()

    async def test_login_logout_closes_existing_websocket_within_budget(self):
        name='work_editor_'+self.basis.workspace_id
        cookie=name+'='+self.cookie_token
        calls=[];revoked_at=[]
        class ObservedClient(Client):
            def __init__(self):
                super().__init__();self.closed_at=None
            async def close(self,code):
                await super().close(code);self.closed_at=time.monotonic()
        def check(workspace,value):
            response=self.client.get('/api/editor-gateway/'+workspace,headers={'Cookie':value})
            calls.append(response.status_code)
            if len(calls)==2:
                self.auth.revoke(self.login_token)
                revoked_at.append(time.monotonic())
            return response.status_code==204
        @asynccontextmanager
        async def connector(*args,**kwargs):
            class Upstream:
                subprotocol=None
                def __aiter__(self):return self
                async def __anext__(self):await asyncio.Event().wait()
                async def send(self,value):pass
            yield Upstream()
        gateway=SocketGateway(
            {self.basis.workspace_id:'ws://member-a:8080'},
            'https://team.example',check,enabled=True,connector=connector,interval=0.5)
        client=ObservedClient();client.cookies={name:self.cookie_token}
        await asyncio.wait_for(gateway.proxy(client,self.basis.workspace_id,'socket'),3)
        self.assertTrue(client.accepted)
        self.assertEqual(calls[:2],[204,204])
        self.assertEqual(calls[-1],503)
        self.assertIn(1008,client.closed)
        self.assertLessEqual(client.closed_at-revoked_at[0],3.0)


class KeepAliveAndPoolTests(unittest.TestCase):
    def test_fixed_lease_check_reuses_keepalive_and_recovers_idle_eof(self):
        import http.server
        import socketserver
        import threading

        accepted = []
        mode = ['ok']

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args): pass
            def do_GET(self):
                if mode[0] == 'drop_once':
                    mode[0] = 'ok'
                    self.close_connection = True
                    try:
                        import socket
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()
                    return
                if mode[0] == 'redirect':
                    self.send_response(302)
                    self.send_header('Location', 'http://127.0.0.1/')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self.end_headers()

        class TrackingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            def get_request(self):
                sock, addr = super().get_request()
                accepted.append(addr)
                return sock, addr

        srv = TrackingServer(('127.0.0.1', 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            check = FixedLeaseCheck(f'http://127.0.0.1:{srv.server_port}')
            try:
                cookie = 'work_editor_' + WORKSPACE + '=' + 'x' * 43
                self.assertTrue(check(WORKSPACE, cookie))
                self.assertTrue(check(WORKSPACE, cookie))
                # Keep-alive reuses the same TCP connection across checks.
                self.assertEqual(len(accepted), 1)
                # Idle keep-alive EOF triggers one clean reconnect within 0.7s budget.
                mode[0] = 'drop_once'
                self.assertTrue(check(WORKSPACE, cookie))
                self.assertEqual(len(accepted), 2)
                # Redirects are strictly rejected without following Location.
                mode[0] = 'redirect'
                self.assertFalse(check(WORKSPACE, cookie))
            finally:
                check.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_create_app_engine_sizes_postgres_pool_without_breaking_sqlite(self):
        from app.db.database import _create_app_engine
        from sqlalchemy.engine import URL

        sqlite_engine = _create_app_engine('sqlite:///:memory:')
        self.assertEqual(sqlite_engine.dialect.name, 'sqlite')
        sqlite_engine.dispose()

        pg_url = URL.create('postgresql+psycopg2', username='u', password='p', host='127.0.0.1', port=5432, database='d')
        pg_engine = _create_app_engine(pg_url)
        try:
            self.assertEqual(pg_engine.pool.size(), 20)
            self.assertEqual(pg_engine.pool._max_overflow, 20)
            self.assertEqual(pg_engine.pool._recycle, 1800)
        finally:
            pg_engine.dispose()


class AuthRequestAndPriorityTests(SyntheticLoginGateContractTests):
    """auth_request時の401/403/503区別と直接APIの503契約、優先ゲート、PREPARE安全性を検証する。"""

    def test_auth_request_distinguishes_auth_authz_and_service_outage(self):
        name = 'work_editor_' + self.basis.workspace_id
        headers = {'Cookie': name + '=' + self.cookie_token}
        auth_headers = {**headers, 'X-Editor-Auth-Request': '1'}

        # 正常時はどちらも204
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=headers).status_code, 204)
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=auth_headers).status_code, 204)

        # サービス障害（editor_gateway=False）はauth_requestでも503を維持（401へ変換しない）
        disabled_runtime = WorkEnvironment(self.service, self.sessions, editor_gateway=False)
        self.main.app.dependency_overrides[get_gateway_environment] = lambda: disabled_runtime
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=auth_headers).status_code, 503)
        self.main.app.dependency_overrides[get_gateway_environment] = lambda: self.runtime

        # 作業基準失効（権限拒否）: 直接APIは503契約維持、auth_requestは403
        self.basis.state = 'REVOKED'
        self.db.commit()
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=headers).status_code, 503)
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=auth_headers).status_code, 403)
        self.basis.state = 'ACTIVE'
        self.db.commit()

        # 編集セッション失効（認証失効）: 直接APIは503契約維持、auth_requestは401
        sess = self.db.get(models.WorkEditingSession, self.session_id)
        sess.revoked_at = datetime.utcnow()
        self.db.commit()
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=headers).status_code, 503)
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=auth_headers).status_code, 401)
        sess.revoked_at = None
        self.db.commit()

        # 合成ログアウト（認証失効）: 直接APIは503契約維持、auth_requestは401
        self.auth.revoke(self.login_token)
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=headers).status_code, 503)
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=auth_headers).status_code, 401)

    def test_synthetic_auth_ledger_corruption_returns_503_not_401(self):
        name = 'work_editor_' + self.basis.workspace_id
        auth_headers = {'Cookie': name + '=' + self.cookie_token, 'X-Editor-Auth-Request': '1'}
        # 台帳ファイル破損時は失効確定(401)にせず503(サービス障害)でfail-closedする
        self.auth.path.write_bytes(b'corrupted-ledger')
        self.assertEqual(self.client.get('/api/editor-gateway/' + self.basis.workspace_id, headers=auth_headers).status_code, 503)

    async def test_priority_async_gate_serves_lease_probe_ahead_of_queued_assets(self):
        from app.task_review_api import _PriorityAsyncGate
        gate = _PriorityAsyncGate(max_active=2, max_low=1)
        order = []
        low_entered = asyncio.Event()
        release_low = asyncio.Event()

        async def low_worker(label):
            async with gate.slot(1):
                order.append(label)
                if label == 'low1':
                    low_entered.set()
                    await release_low.wait()

        async def high_worker():
            async with gate.slot(0):
                order.append('probe')

        t1 = asyncio.create_task(low_worker('low1'))
        await asyncio.wait_for(low_entered.wait(), 1.0)
        t2 = asyncio.create_task(low_worker('low2'))
        await asyncio.sleep(0.01)
        t3 = asyncio.create_task(high_worker())
        await asyncio.sleep(0.01)
        # priority=0のprobeはlow1実行中でもmax_active=2の空き枠で先行できる
        await asyncio.wait_for(t3, 1.0)
        release_low.set()
        await asyncio.wait_for(asyncio.gather(t1, t2), 1.0)
        self.assertEqual(order, ['low1', 'probe', 'low2'])

    def test_prepared_handles_reconnect_non_idle_tx_and_missing_statement(self):
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        from app.db.prepared import ensure_prepared, execute_prepared, _PREPARED_BY_CONN

        class FakeInfo:
            def __init__(self, status=0):
                self.transaction_status = status

        class FakeCursor:
            def __init__(self, driver):
                self.driver = driver
            def execute(self, sql):
                self.driver.executed.append(sql)
                self.driver.prepared_names.add(sql.split()[1])
            def close(self):
                pass

        class FakeDriver:
            def __init__(self, status=0):
                self.autocommit = False
                self.info = FakeInfo(status)
                self.executed = []
                self.prepared_names = set()
            def cursor(self):
                return FakeCursor(self)

        class FakeDB:
            def __init__(self, driver, execute_side_effect=None):
                self._driver = driver
                self._bind = type('B', (), {'dialect': type('D', (), {'name': 'postgresql'})()})()
                self.rolled_back = 0
                self.executed = []
                self._side_effect = execute_side_effect
            def get_bind(self):
                return self._bind
            def connection(self):
                return type('C', (), {'connection': type('F', (), {'driver_connection': self._driver})()})()
            def rollback(self):
                self.rolled_back += 1
            def execute(self, sql, params):
                self.executed.append((sql.text, params))
                if self._side_effect is not None:
                    return self._side_effect(sql.text, params)
                return 'OK'

        sa_sql = text('SELECT :x AS v')
        spec = (('p_test', 'text', sa_sql, ('x',)),)

        # 外部トランザクション中(tx_status != 0)はautocommitを切り替えず安全にスキップする
        busy_driver = FakeDriver(status=2)
        busy_db = FakeDB(busy_driver)
        ensure_prepared(busy_db, spec)
        self.assertEqual(busy_driver.executed, [])
        self.assertEqual(execute_prepared(busy_db, 'p_test', sa_sql, {'x': 1}, ('x',)), 'OK')
        self.assertEqual(busy_db.executed[0][0], 'SELECT :x AS v')

        # 接続再生成時は新しいdriverに対してPREPAREされる
        d1 = FakeDriver(status=0)
        db1 = FakeDB(d1)
        ensure_prepared(db1, spec)
        self.assertIn('p_test', d1.prepared_names)
        d2 = FakeDriver(status=0)
        db2 = FakeDB(d2)
        ensure_prepared(db2, spec)
        self.assertIn('p_test', d2.prepared_names)

        # 26000 (DEALLOCATE等) 発生時はキャッシュを破棄し、fallback_on_missing=Trueで再実行する
        def fail_execute_once(sql_text, params):
            if sql_text.startswith('EXECUTE '):
                orig = type('PgErr', (Exception,), {'pgcode': '26000'})()
                raise DBAPIError('EXECUTE p_test', {}, orig)
            return 'FALLBACK_OK'

        db_missing = FakeDB(d1, execute_side_effect=fail_execute_once)
        res = execute_prepared(db_missing, 'p_test', sa_sql, {'x': 1}, ('x',), fallback_on_missing=True)
        self.assertEqual(res, 'FALLBACK_OK')
        self.assertEqual(db_missing.rolled_back, 1)
        self.assertNotIn('p_test', _PREPARED_BY_CONN.get(d1, set()))
