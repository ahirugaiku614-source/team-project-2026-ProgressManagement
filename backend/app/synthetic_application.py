"""合成専用appを組み立てる。通常appの認証依存・global状態は変更しない。"""
from contextlib import contextmanager, ExitStack
from datetime import datetime
import logging
import time

from fastapi import Depends, FastAPI, HTTPException, Request, Security, APIRouter
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from app.authentication import verify_firebase_token,security
from app.synthetic_auth import SyntheticAuthDenied, SyntheticAuthUnavailable


def build_synthetic_app(base_app,auth,origin):
    """明示bootstrapまたはテストからだけ呼ぶ。認証以外のrouteは製品を共有する。"""
    from urllib.parse import urlsplit
    parsed=urlsplit(origin)
    if parsed.scheme!='https' or parsed.netloc not in ('127.0.0.1:28443','localhost:28443') or parsed.path or parsed.query or parsed.fragment:
        raise ValueError('Fixed isolated TLS origin required')
    app=FastAPI(title='STAGE10 合成実機検証専用',exception_handlers=dict(base_app.exception_handlers))
    app.include_router(base_app.router)
    from app.db.database import get_db
    from app import models

    def principal(request:Request,res:HTTPAuthorizationCredentials=Security(security),db=Depends(get_db)):
        try:
            current=auth.authenticate(res.credentials)
            user=db.query(models.User).filter_by(firebase_uid=current['firebase_uid']).first()
            if user is None or user.email!=current['email']:raise SyntheticAuthDenied()
            request.state.synthetic_digest=current['session_digest']
            return {'uid':current['firebase_uid'],'email':current['email'],'name':current['name']}
        except SyntheticAuthUnavailable:
            raise HTTPException(503,detail={'code':'SYNTHETIC_AUTH_UNAVAILABLE'}) from None
        except SyntheticAuthDenied:
            raise HTTPException(401,detail={'code':'SYNTHETIC_AUTH_REQUIRED'}) from None
        except Exception:
            # 台帳・DBを読めない状態を、失効確定や認証成功として返さない。
            raise HTTPException(503,detail={'code':'SYNTHETIC_AUTH_UNAVAILABLE'}) from None

    app.dependency_overrides[verify_firebase_token]=principal

    class AuthRoute(APIRoute):
        def get_route_handler(self):
            original=super().get_route_handler()
            async def safe(request):
                try:return await original(request)
                except RequestValidationError:return JSONResponse(status_code=422,content={'detail':{'code':'INVALID_SYNTHETIC_LOGIN'}})
                except SyntheticAuthUnavailable:return JSONResponse(status_code=503,content={'detail':{'code':'SYNTHETIC_AUTH_UNAVAILABLE'}})
                except SyntheticAuthDenied:return JSONResponse(status_code=401,content={'detail':{'code':'SYNTHETIC_AUTH_REQUIRED'}})
                except HTTPException:raise
                except Exception:return JSONResponse(status_code=503,content={'detail':{'code':'SYNTHETIC_AUTH_UNAVAILABLE'}})
            return safe
    class Login(BaseModel):
        model_config=ConfigDict(extra='forbid')
        account:Literal['A','B']
        password:str=Field(min_length=20,max_length=256,repr=False)
    router=APIRouter(route_class=AuthRoute)
    @router.post('/api/synthetic/login')
    def login(request:Request,payload:Login):
        if request.headers.get('origin')!=origin:raise SyntheticAuthDenied()
        return auth.login(payload.account,payload.password)

    @router.post('/api/synthetic/logout')
    def logout(current=Depends(principal),res:HTTPAuthorizationCredentials=Security(security)):
        auth.revoke(res.credentials)
        return {'state':'REVOKED','environment':'SYNTHETIC_ONLY'}
    app.include_router(router)

    class SyntheticMarkerMiddleware:
        def __init__(self,app):
            self.app=app
        async def __call__(self,scope,receive,send):
            if scope['type']!='http':
                await self.app(scope,receive,send)
                return
            async def send_with_headers(message):
                if message['type']=='http.response.start':
                    raw_headers=[(k,v) for k,v in message.get('headers',[])
                                 if k.lower() not in (b'x-stage10-environment',b'cache-control')]
                    raw_headers.extend([
                        (b'x-stage10-environment',b'synthetic-only'),
                        (b'cache-control',b'no-store'),
                    ])
                    message={**message,'headers':raw_headers}
                await send(message)
            await self.app(scope,receive,send_with_headers)
    app.add_middleware(SyntheticMarkerMiddleware)
    return app


from app import models as _models
from app.submission_provider import (
    EditorAuthenticationDenied as _EditorAuthenticationDenied,
    EditorAuthorizationDenied as _EditorAuthorizationDenied,
    ProviderUnavailable as _ProviderUnavailable,
)
from app.submissions import lock_target as _lock_target
from app.work_environment import SnapshotEditingSessions as _SnapshotEditingSessions, _UNSET as _ENV_UNSET


class _BoundSessions(_SnapshotEditingSessions):
    """合成ログイン台帳へ結合されたセッション検証器。要求ごとにクラス再生成しない。"""

    def __init__(self, db, auth, login_digest=None):
        super().__init__(db)
        self._auth = auth
        self._login_digest = login_digest

    def _verify_login_binding(self, evidence, session_id, target, actor_identity=None):
        started = time.perf_counter()
        try:
            if actor_identity is None:
                actor = self.db.get(_models.User, target.student_id)
                actor_identity = (actor.id, actor.firebase_uid) if actor is not None else None
            if actor_identity is None or actor_identity[0] != target.student_id:
                raise _EditorAuthorizationDenied('Synthetic editing member mismatch')
            end = self._auth.verify_binding(session_id, actor_identity[1])
            if end <= int(time.time()):
                raise _EditorAuthenticationDenied('Synthetic login expired')
        except (_EditorAuthenticationDenied, _EditorAuthorizationDenied):
            raise
        except SyntheticAuthUnavailable:
            raise _ProviderUnavailable('Synthetic auth ledger is unavailable') from None
        except SyntheticAuthDenied:
            raise _EditorAuthenticationDenied('Synthetic login revoked or expired') from None
        except Exception:
            raise _ProviderUnavailable('Synthetic editing session is unavailable') from None
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            if elapsed_ms >= 100:
                logging.getLogger(__name__).warning(
                    'Synthetic login binding verification elapsed_ms=%.1f', elapsed_ms)
        return evidence

    def verify(self, target, session_id, generation, *, prelocked_target=None):
        evidence = super().verify(target, session_id, generation, prelocked_target=prelocked_target)
        return self._verify_login_binding(evidence, session_id, target)

    def verify_workspace(self, workspace_id, session_id, *, records=None, prelocked_target=None, preloaded_revision=_ENV_UNSET):
        actor_identity = (records[2].id, records[2].firebase_uid) if records is not None else None
        evidence = super().verify_workspace(
            workspace_id, session_id, records=records,
            prelocked_target=prelocked_target, preloaded_revision=preloaded_revision)
        return self._verify_login_binding(evidence, session_id, evidence.target, actor_identity)

    @contextmanager
    def resume_snapshot(self, target, actor, basis, source, session_id):
        import calendar
        if (self._login_digest is None or source.editing_session_id == session_id
                or source.state != 'SUBMITTED' or source.submitted_at is None):
            raise _ProviderUnavailable('Snapshot resume unavailable')
        fields = ('id', 'student_id', 'team_id', 'project_id', 'task_id', 'folder_path', 'request_id',
                  'editing_session_id', 'permit_id', 'permit_digest', 'state', 'git_ref', 'commit_id',
                  'file_count', 'total_bytes', 'created_at', 'submitted_at')
        expected = tuple(getattr(source, name) for name in fields)

        def check_sessions():
            rows = (self.db.query(_models.WorkEditingSession)
                .filter(_models.WorkEditingSession.id.in_([source.editing_session_id, session_id]))
                .order_by(_models.WorkEditingSession.id).with_for_update().populate_existing().all())
            by_id = {row.id: row for row in rows}
            old = by_id.get(source.editing_session_id)
            now = datetime.utcnow()
            if (old is None or old.capture_policy != self.capture_policy or old.revoked_at is not None
                    or old.basis_id != basis.id or old.member_id != actor.id
                    or not source.created_at <= source.submitted_at < old.expires_at <= now):
                raise _ProviderUnavailable('Snapshot source session unavailable')
            current = (self.db.query(_models.TaskSubmission).filter_by(id=source.id)
                       .with_for_update().populate_existing().first())
            if current is None or tuple(getattr(current, name) for name in fields) != expected:
                raise _ProviderUnavailable('Snapshot source changed')
            evidence = _SnapshotEditingSessions.verify(self, target, session_id, basis.source_generation, prelocked_target=target)
            if (evidence.basis_id, evidence.workspace_id) != (basis.id, basis.workspace_id):
                raise _ProviderUnavailable('Snapshot resume binding unavailable')

        check_sessions()
        started_at = calendar.timegm(source.created_at.utctimetuple())
        captured_at = calendar.timegm(source.submitted_at.utctimetuple())
        with ExitStack() as stack:
            try:
                check_login = stack.enter_context(self._auth.snapshot_resume(
                    source.editing_session_id, session_id,
                    self._login_digest, actor.firebase_uid, started_at, captured_at))
            except SyntheticAuthDenied:
                raise _ProviderUnavailable('Snapshot login unavailable') from None

            def check():
                check_sessions()
                try:
                    check_login()
                except SyntheticAuthDenied:
                    raise _ProviderUnavailable('Snapshot login unavailable') from None

            check()
            yield check

    def open(self, actor, basis):
        from uuid import uuid4
        from datetime import timedelta
        if self._login_digest is None:
            raise _ProviderUnavailable('Synthetic login is required')
        target = _lock_target(self.db, actor, basis.team_id, basis.project_id, basis.task_id)
        if actor.id != basis.member_id or basis.state != 'ACTIVE':
            raise _ProviderUnavailable('Editing binding unavailable')
        row = _models.WorkEditingSession(id=str(uuid4()), basis_id=basis.id, member_id=actor.id,
            capture_policy=self.capture_policy, expires_at=datetime.utcnow() + timedelta(minutes=10))
        self.db.add(row)
        try:
            self.db.flush()
            # binding作成前は共通DB検証だけを明示実行。未結合状態を成功と返さない。
            _SnapshotEditingSessions.verify(self, target, row.id, basis.source_generation, prelocked_target=target)
            expires = self._auth.bind(row.id, self._login_digest, actor.firebase_uid)
            row.expires_at = min(row.expires_at, datetime.utcfromtimestamp(expires))
            self.verify(target, row.id, basis.source_generation, prelocked_target=target)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise _ProviderUnavailable('Synthetic session outcome unavailable') from None
        return {'session_id': row.id, 'expires_at': row.expires_at, 'capture_policy': self.capture_policy}


def bound_sessions(db, auth, login_digest=None):
    """編集セッションを合成ログイン台帳へ結合する。cookie gateは同じ結合を照会する。"""
    return _BoundSessions(db, auth, login_digest)
