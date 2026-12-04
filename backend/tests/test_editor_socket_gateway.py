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
from app.editor_socket_gateway import FixedLeaseCheck,SocketGateway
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
        @asynccontextmanager
        async def connect(endpoint,**kwargs):
            self.connected.append((endpoint,kwargs))
            class Upstream:
                subprotocol=None
                def __aiter__(self):return self
                async def __anext__(self):await asyncio.Event().wait()
                async def send(self,value):pass
            yield Upstream()
        return SocketGateway({WORKSPACE:'ws://member-a:8080'},'https://team.example',check,
                             enabled=True,connector=connect,interval=0.01,**options)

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
