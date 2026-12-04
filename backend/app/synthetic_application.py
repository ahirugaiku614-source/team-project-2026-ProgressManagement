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
from app.synthetic_auth import SyntheticAuthDenied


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

    @app.middleware('http')
    async def synthetic_marker(request,call_next):
        response=await call_next(request)
        response.headers['X-Stage10-Environment']='synthetic-only'
        response.headers['Cache-Control']='no-store'
        return response
    return app


def bound_sessions(db,auth,login_digest=None):
    """編集セッションを合成ログイン台帳へ結合する。cookie gateは同じ結合を照会する。"""
    from uuid import uuid4
    from datetime import timedelta
    from app import models
    from app.work_environment import SnapshotEditingSessions
    from app.submissions import lock_target
    from app.submission_provider import ProviderUnavailable
    def verify_login_binding(evidence,session_id,target,actor_identity=None):
        started=time.perf_counter()
        try:
            if actor_identity is None:
                actor=db.get(models.User,target.student_id)
                actor_identity=(actor.id,actor.firebase_uid) if actor is not None else None
            if actor_identity is None or actor_identity[0]!=target.student_id:raise SyntheticAuthDenied()
            end=auth.verify_binding(session_id,actor_identity[1])
            if end<=int(time.time()):raise SyntheticAuthDenied()
        except Exception:raise ProviderUnavailable('Synthetic editing session is unavailable') from None
        finally:
            elapsed_ms=(time.perf_counter()-started)*1000
            if elapsed_ms>=100:
                logging.getLogger(__name__).warning(
                    'Synthetic login binding verification elapsed_ms=%.1f',elapsed_ms)
        return evidence
    class BoundSessions(SnapshotEditingSessions):
        def verify(self,target,session_id,generation):
            evidence=super().verify(target,session_id,generation)
            return verify_login_binding(evidence,session_id,target)

        def verify_workspace(self,workspace_id,session_id,*,records=None):
            actor_identity=(records[2].id,records[2].firebase_uid) if records is not None else None
            evidence=super().verify_workspace(workspace_id,session_id,records=records)
            return verify_login_binding(evidence,session_id,evidence.target,actor_identity)

        @contextmanager
        def resume_snapshot(self,target,actor,basis,source,session_id):
            import calendar
            if (login_digest is None or source.editing_session_id==session_id
                    or source.state!='SUBMITTED' or source.submitted_at is None):
                raise ProviderUnavailable('Snapshot resume unavailable')
            fields=('id','student_id','team_id','project_id','task_id','folder_path','request_id',
                    'editing_session_id','permit_id','permit_digest','state','git_ref','commit_id',
                    'file_count','total_bytes','created_at','submitted_at')
            expected=tuple(getattr(source,name) for name in fields)
            def check_sessions():
                rows=(db.query(models.WorkEditingSession)
                    .filter(models.WorkEditingSession.id.in_([source.editing_session_id,session_id]))
                    .order_by(models.WorkEditingSession.id).with_for_update().populate_existing().all())
                by_id={row.id:row for row in rows}
                old=by_id.get(source.editing_session_id)
                now=datetime.utcnow()
                if (old is None or old.capture_policy!=self.capture_policy or old.revoked_at is not None
                        or old.basis_id!=basis.id or old.member_id!=actor.id
                        or not source.created_at<=source.submitted_at<old.expires_at<=now):
                    raise ProviderUnavailable('Snapshot source session unavailable')
                current=(db.query(models.TaskSubmission).filter_by(id=source.id)
                         .with_for_update().populate_existing().first())
                if current is None or tuple(getattr(current,name) for name in fields)!=expected:
                    raise ProviderUnavailable('Snapshot source changed')
                evidence=SnapshotEditingSessions.verify(self,target,session_id,basis.source_generation)
                if (evidence.basis_id,evidence.workspace_id)!=(basis.id,basis.workspace_id):
                    raise ProviderUnavailable('Snapshot resume binding unavailable')
            check_sessions()
            started_at=calendar.timegm(source.created_at.utctimetuple())
            captured_at=calendar.timegm(source.submitted_at.utctimetuple())
            with ExitStack() as stack:
                try:
                    check_login=stack.enter_context(auth.snapshot_resume(source.editing_session_id,session_id,
                        login_digest,actor.firebase_uid,started_at,captured_at))
                except SyntheticAuthDenied:
                    raise ProviderUnavailable('Snapshot login unavailable') from None
                def check():
                    check_sessions()
                    try:check_login()
                    except SyntheticAuthDenied:raise ProviderUnavailable('Snapshot login unavailable') from None
                check()
                yield check

        def open(self,actor,basis):
            if login_digest is None:raise ProviderUnavailable('Synthetic login is required')
            target=lock_target(db,actor,basis.team_id,basis.project_id,basis.task_id)
            if actor.id!=basis.member_id or basis.state!='ACTIVE':raise ProviderUnavailable('Editing binding unavailable')
            row=models.WorkEditingSession(id=str(uuid4()),basis_id=basis.id,member_id=actor.id,
                capture_policy=self.capture_policy,expires_at=datetime.utcnow()+timedelta(minutes=10))
            db.add(row)
            try:
                db.flush()
                # binding作成前は共通DB検証だけを明示実行。未結合状態を成功と返さない。
                SnapshotEditingSessions.verify(self,target,row.id,basis.source_generation)
                expires=auth.bind(row.id,login_digest,actor.firebase_uid)
                row.expires_at=min(row.expires_at,datetime.utcfromtimestamp(expires))
                self.verify(target,row.id,basis.source_generation)
                db.commit()
            except Exception:
                db.rollback();raise ProviderUnavailable('Synthetic session outcome unavailable') from None
            return {'session_id':row.id,'expires_at':row.expires_at,'capture_policy':self.capture_policy}
    return BoundSessions(db)
