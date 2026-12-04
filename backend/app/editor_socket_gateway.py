"""継続中WebSocketの期限・失効を監視する専用gateway。DB資格情報を持たない。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import math
import threading
import time
from urllib.parse import urlsplit,quote
import urllib.request
import urllib.error
from uuid import UUID

from fastapi import FastAPI,WebSocket,WebSocketDisconnect


AUTH_CHECK_TIMEOUT=1.0
# A 204 proves authorization only as of the query start, not its later response time.
AUTH_LEASE_SECONDS=1.5
AUTH_CHECK_WORKERS=8
CLIENT_CLOSE_TIMEOUT=0.3
MAX_UPSTREAM_HANDSHAKES=8
_auth_check_pool=ThreadPoolExecutor(max_workers=AUTH_CHECK_WORKERS,thread_name_prefix='editor-auth')
_auth_check_slots=threading.BoundedSemaphore(AUTH_CHECK_WORKERS)


class GatewayDenied(RuntimeError):pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


class FixedLeaseCheck:
    """固定FastAPIの読取りgateだけを呼ぶ。URLは利用者の入力から作らない。"""
    def __init__(self,base):
        url=urlsplit(base)
        if url.scheme!='http' or url.username or url.password or url.path not in ('','/') or url.query or url.fragment:raise ValueError('Invalid manager endpoint')
        self.base=base.rstrip('/')
        # proxy環境変数による迂回・リダイレクトを無効にする。
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())

    def __call__(self,workspace,cookie):
        started=time.monotonic()
        try:
            request=urllib.request.Request(self.base+'/api/editor-gateway/'+workspace,headers={'Cookie':cookie})
            with self.opener.open(request,timeout=0.7) as response:
                elapsed_ms=(time.monotonic()-started)*1000
                logging.getLogger(__name__).info(
                    'Authorization endpoint response status=%d elapsed_ms=%.1f',
                    response.status,elapsed_ms)
                return response.status==204
        except urllib.error.HTTPError as error:
            elapsed_ms=(time.monotonic()-started)*1000
            logging.getLogger(__name__).warning(
                'Authorization endpoint rejected (status=%d, elapsed_ms=%.1f)',
                error.code,elapsed_ms)
            return False
        except Exception as error:
            elapsed_ms=(time.monotonic()-started)*1000
            logging.getLogger(__name__).warning(
                'Authorization endpoint failed (%s, elapsed_ms=%.1f)',
                type(error).__name__,elapsed_ms)
            return False


class SocketGateway:
    def __init__(self,targets,origin,check,*,enabled=False,connector=None,interval=0.5,upstream_cookie_names=()):
        parsed=urlsplit(origin)
        if parsed.scheme!='https' or parsed.username or parsed.password or parsed.path not in ('','/') or parsed.query or parsed.fragment:raise ValueError('TLS origin required')
        if type(interval) not in (int,float) or not 0<interval<=1:raise ValueError('Invalid lease interval')
        for workspace,base in targets.items():
            if str(UUID(workspace))!=workspace:raise ValueError('Invalid workspace')
            endpoint=urlsplit(base)
            if endpoint.scheme!='ws' or endpoint.username or endpoint.password or endpoint.path not in ('','/') or endpoint.query or endpoint.fragment:raise ValueError('Invalid editor endpoint')
        if len(set(targets.values()))!=len(targets):raise ValueError('Editor endpoints must be separate')
        for name in upstream_cookie_names:
            # Cookie名はPython変数名ではない。code-serverのハイフンを含む名前を
            # 許可する一方、区切り・改行・管理capabilityの転送は引き続き拒否する。
            import re
            if (not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',name)
                    or name.startswith('work_editor_')):raise ValueError('Invalid upstream cookie policy')
        self.targets=dict(targets);self.origin=origin.rstrip('/');self.check=check
        self.upstream_cookie_names=tuple(upstream_cookie_names)
        self.enabled,self.connector,self.interval=enabled,connector,interval
        self.active_handshakes=0

    async def authorization_probe(self,workspace,cookie,*,valid_until=None):
        loop=asyncio.get_running_loop()
        started=loop.time()
        if valid_until is not None and started>=valid_until:return None
        if not _auth_check_slots.acquire(blocking=False):
            logging.getLogger(__name__).warning('Authorization probe capacity reached')
            return None
        try:future=_auth_check_pool.submit(self.check,workspace,cookie)
        except Exception as error:
            _auth_check_slots.release()
            logging.getLogger(__name__).warning('Authorization worker failed (%s)',type(error).__name__)
            return None
        future.add_done_callback(lambda _: _auth_check_slots.release())
        wrapped=asyncio.wrap_future(future)
        wrapped.add_done_callback(lambda result: result.exception() if not result.cancelled() else None)
        timeout=AUTH_CHECK_TIMEOUT
        if valid_until is not None:timeout=min(timeout,max(0.0,valid_until-loop.time()))
        if timeout<=0:return None
        try:authorized=await asyncio.wait_for(asyncio.shield(wrapped),timeout=timeout)
        except asyncio.CancelledError:raise
        except Exception as error:
            logging.getLogger(__name__).warning('Authorization probe failed (%s)',type(error).__name__)
            return None
        finished=loop.time()
        expires=started+AUTH_LEASE_SECONDS
        if finished>=started+AUTH_CHECK_TIMEOUT:
            logging.getLogger(__name__).warning('Authorization probe exceeded its deadline')
            return None
        if authorized is not True or finished>=expires or (valid_until is not None and finished>=valid_until):
            return None
        return started,expires

    async def allowed(self,workspace,cookie):
        return await self.authorization_probe(workspace,cookie) is not None

    async def close_client(self,client,code=1008):
        try:await asyncio.wait_for(client.close(code=code),timeout=CLIENT_CLOSE_TIMEOUT)
        except Exception as error:
            logging.getLogger(__name__).warning('Browser socket close failed (%s)',type(error).__name__)

    async def monitor(self,workspace,cookie,grant):
        loop=asyncio.get_running_loop()
        next_check=grant[0]+self.interval
        valid_until=grant[1]
        while True:
            now=loop.time()
            if now>=valid_until:raise GatewayDenied()
            await asyncio.sleep(max(0.0,min(next_check,valid_until)-now))
            if loop.time()>=valid_until:raise GatewayDenied()
            renewed=await self.authorization_probe(workspace,cookie,valid_until=valid_until)
            if renewed is None:raise GatewayDenied()
            valid_until=renewed[1]
            next_check+=self.interval
            now=loop.time()
            if next_check<=now:
                next_check+=(math.floor((now-next_check)/self.interval)+1)*self.interval

    async def proxy(self,client,workspace,rest,query=''):
        if (self.enabled is not True or workspace not in self.targets or client.headers.get('origin')!=self.origin
                or any(part in ('.','..') for part in rest.split('/')) or '\\' in rest
                or any(ord(c)<32 for c in rest+query)):
            await self.close_client(client);return
        # 固定workspaceに対応するcookie一つだけを認可側へ渡す。他のcookieや
        # Firebase Bearerをcode-serverへ転送しない。
        name='work_editor_'+workspace;token=client.cookies.get(name,'')
        import re
        if not re.fullmatch('[A-Za-z0-9_-]{43}',token):await self.close_client(client);return
        cookie=name+'='+token
        if not await self.allowed(workspace,cookie):await self.close_client(client);return
        endpoint=self.targets[workspace].rstrip('/')+'/'+quote(rest,safe='/@:+,;=-._~')+('?' + query if query else '')
        connector=self.connector
        if connector is None:
            # 既存uvicorn[standard]の依存を使用する。利用不能なら接続を拒否する。
            from websockets.asyncio.client import connect
            connector=connect
        offered=client.scope.get('subprotocols',[])
        forwarded={name:client.cookies[name] for name in self.upstream_cookie_names if name in client.cookies}
        if any(len(value)>4096 or any(ord(c)<32 or c in ';\r\n' for c in value) for value in forwarded.values()):
            await client.close(code=1008);return
        headers={'X-Forwarded-Host':urlsplit(self.origin).netloc,'X-Forwarded-Proto':'https'}
        if forwarded:headers['Cookie']='; '.join(name+'='+value for name,value in forwarded.items())
        transport_logger=logging.getLogger('team_editor_proxy.transport')
        transport_logger.disabled=True
        if self.active_handshakes>=MAX_UPSTREAM_HANDSHAKES:
            await self.close_client(client,1013);return
        self.active_handshakes+=1
        handshake_slot=True
        try:
            async with connector(endpoint,origin=self.origin,subprotocols=offered,
                    # 実code-serverの初回握手には約10秒かかる場合がある。
                    # これは接続成立前だけの上限で、認可照会・継続監視の期限とは別。
                    # 待機後も現在認可を再検査し、失効した接続をacceptしない。
                    additional_headers=headers,logger=transport_logger,open_timeout=10,close_timeout=0.3,max_size=1024*1024,max_queue=8,compression=None,proxy=None) as upstream:
                self.active_handshakes-=1;handshake_slot=False
                grant=await self.authorization_probe(workspace,cookie)
                if grant is None:raise GatewayDenied()
                await client.accept(subprotocol=getattr(upstream,'subprotocol',None))
                async def outward():
                    while True:
                        message=await client.receive()
                        if message['type']=='websocket.disconnect':return
                        value=message.get('text') if message.get('text') is not None else message.get('bytes')
                        if not isinstance(value,(str,bytes)) or len(value.encode() if isinstance(value,str) else value)>1024*1024:raise GatewayDenied()
                        await upstream.send(value)
                async def inward():
                    async for message in upstream:
                        if isinstance(message,str):await client.send_text(message)
                        else:await client.send_bytes(message)
                tasks=[asyncio.create_task(f()) for f in (outward,inward,lambda:self.monitor(workspace,cookie,grant))]
                try:
                    done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                    # 認可失効・通信異常を検知したら転送taskを直ちに中止する。
                    # 上流のcloseや後処理を待ってからブラウザーを閉じると、失効の
                    # 通知時間へ上流側の遅延が加算されるため、こちらを先に閉じる。
                    for task in tasks:
                        if task not in done:task.cancel()
                    await self.close_client(client)
                    for task in done:task.result()
                finally:
                    for task in tasks:task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
        except Exception as error:
            # 失効・期限・検証不能・通信断はいずれも接続を継続しない。
            logging.getLogger(__name__).warning('Editor upstream connection denied (%s)',type(error).__name__)
        finally:
            if handshake_slot:self.active_handshakes-=1
            await self.close_client(client)


def create_app(gateway):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    @app.websocket('/code-server/{workspace}/{rest:path}')
    async def socket(client:WebSocket,workspace:str,rest:str):
        await gateway.proxy(client,workspace,rest,client.url.query)
    return app


if __name__=='__main__':
    # 外部公開はしない。operatorが用意した固定設定だけを別bootstrapから読む。
    from app.workspace_bootstrap import socket_gateway_main
    socket_gateway_main()
