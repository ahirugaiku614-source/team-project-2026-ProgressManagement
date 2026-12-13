"""通常のFirebase入口。合成認証への切替・fallbackは持たない。"""
# 通常起動は従来どおりFirebase credentialの初期化を要求する。
from app.firebase import verify_firebase_token as _firebase_startup
from app import application_routes as _routes

# 既存のapp.main公開関数・依存関数の参照を維持する。API定義は一か所だけ。
globals().update({name: value for name, value in vars(_routes).items() if not name.startswith('__')})
# 通常入口だけのEditor/実行APIを、共有のappそのものへ追加しない。
# 同じprocessで通常入口が先にimportされても、合成入口へ旧Editor APIや
# Firebase専用の依存関数が混入しないよう、既存routeを独立したappへ登録する。
# routeの認証・認可関数は同じものを再利用し、CORSと例外処理も引き継ぐ。
from contextlib import asynccontextmanager
import os
from app.message_retention_scheduler import MessageRetentionScheduler


@asynccontextmanager
async def lifespan(_app):
    scheduler = MessageRetentionScheduler(_routes.engine)
    cleanup_runner = None
    if os.environ.get('PHASE1_LEASE_BACKEND_ONLY') != '1':
        scheduler.start()
        if not getattr(_app.state, 'has_provisioning_runner', False):
            from app.db.database import SessionLocal
            from app.provisioning_jobs import ProvisioningRunner
            cleanup_runner = ProvisioningRunner(None, SessionLocal)
            cleanup_runner.start()
    try:
        yield
    finally:
        if cleanup_runner is not None:
            cleanup_runner.close()
        scheduler.stop()


app = FastAPI(lifespan=lifespan, title=_routes.app.title, version=_routes.app.version,
              middleware=list(_routes.app.user_middleware),
              exception_handlers=dict(_routes.app.exception_handlers))
app.include_router(_routes.app.router)
from app.editor_api import create_editor_router
app.include_router(create_editor_router(get_project_team_member,get_accessible_project))
from app.execution_api import create_execution_router
app.include_router(create_execution_router(get_project_team_member,get_accessible_project))
from app.editor_password_api import router as editor_password_router
app.include_router(editor_password_router)
