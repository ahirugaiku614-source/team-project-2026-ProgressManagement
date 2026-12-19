"""タスク限定収集を既存ChangeRequestへ接続する公開入口。

ローカル連携の担当範囲内テキスト以外は本文を扱わず、OID・ref・絶対パスは公開しない。
HTTPパラメーターから模擬providerや模擬検証器を選択する機能は設けない。
"""
import asyncio
from contextlib import asynccontextmanager, contextmanager, ExitStack
import heapq
import logging
import os
import re
import threading
import time
import weakref
from datetime import datetime
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import models
from app.db.database import get_db
from app.project_storage import get_project_storage, StorageConflict, StorageUnavailable
from app.review_git import ReviewInvalid, ReviewLimit
from app.submission_targets import TargetForbidden, TargetInvalid, TargetConflict
from app.submissions import lock_target, lock_target_readonly, validate_readonly_target_row, submit
from app.submission_api import SubmissionRequest
from app.submission_provider import (
    EditorAuthenticationDenied,
    EditorAuthorizationDenied,
    ProviderUnavailable,
    get_submission_provider,
)
from app.submission_authorization import DeniedSessionVerifier, VerifiedSession, check_session
from app.task_review import TaskReviewService, TaskReviewError, DeniedWorkspaces
from app.task_review_lifecycle import require_lifecycle

EDITOR_GATE_SLOW_LOG_MS = float(os.environ.get('EDITOR_GATE_SLOW_LOG_MS', '500'))
# イベントループ上で優先度付き同時実行数を制御し、1ワーカー当たりのDB/GIL競合と
# 静的アセット群による0.7s WebSocket期限検査の待ち行列飢餓を同時に防ぐ。
_GATE_ASYNC_GATES: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class _PriorityAsyncGate:
    """全体の同時DB実行数をmax_activeに抑えつつ、WebSocket期限検査(priority=0)を優先する。"""

    def __init__(self, max_active=2, max_low=1):
        self._max_active = max_active
        self._max_low = max_low
        self._active = 0
        self._low_active = 0
        self._seq = 0
        self._waiters = []

    @asynccontextmanager
    async def slot(self, priority):
        while self._waiters and self._waiters[0][2].done():
            heapq.heappop(self._waiters)
        is_low = priority > 0
        can_enter = (
            self._active < self._max_active
            and (not self._waiters or self._waiters[0][0] > priority)
            and (not is_low or (self._active == self._low_active and self._low_active < self._max_low))
        )
        if can_enter:
            self._active += 1
            if is_low:
                self._low_active += 1
        else:
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            self._seq += 1
            heapq.heappush(self._waiters, (priority, self._seq, fut))
            try:
                await fut
            except BaseException:
                if fut.done() and not fut.cancelled():
                    self._release(is_low)
                raise
        try:
            yield
        finally:
            self._release(is_low)

    def _release(self, was_low):
        self._active -= 1
        if was_low:
            self._low_active -= 1
        while self._waiters:
            prio, _, fut = self._waiters[0]
            if fut.done():
                heapq.heappop(self._waiters)
                continue
            if prio == 0 and self._active < self._max_active:
                heapq.heappop(self._waiters)
                self._active += 1
                fut.set_result(None)
                continue
            if prio > 0 and self._active == self._low_active and self._low_active < self._max_low:
                heapq.heappop(self._waiters)
                self._active += 1
                self._low_active += 1
                fut.set_result(None)
                continue
            break


def _get_gate_admission():
    loop = asyncio.get_running_loop()
    gate = _GATE_ASYNC_GATES.get(loop)
    if gate is None:
        max_low = max(1, min(4, int(os.environ.get('EDITOR_GATE_MAX_CONCURRENCY', '2'))))
        max_active = max(max_low, min(8, int(os.environ.get('EDITOR_GATE_TOTAL_CONCURRENCY', '4'))))
        gate = _PriorityAsyncGate(max_active=max_active, max_low=max_low)
        _GATE_ASYNC_GATES[loop] = gate
    return gate
_POSTGRES_GATE_ACCESS_SQL = text("""
SELECT a.session_id AS session_id,
       a.workspace_id AS workspace_id,
       a.expires_at AS access_expires_at,
       s.id AS s_id,
       s.basis_id AS s_basis_id,
       s.member_id AS s_member_id,
       s.capture_policy AS s_capture_policy,
       s.revoked_at AS s_revoked_at,
       s.expires_at AS s_expires_at,
       b.id AS b_id,
       b.member_id AS b_member_id,
       b.team_id AS b_team_id,
       b.project_id AS b_project_id,
       b.task_id AS b_task_id,
       b.workspace_id AS b_workspace_id,
       b.source_generation AS b_source_generation,
       b.folder_path AS b_folder_path,
       b.binding_version AS b_binding_version,
       b.base_commit AS b_base_commit,
       b.policy_version AS b_policy_version,
       b.state AS b_state,
       u.id AS u_id,
       u.firebase_uid AS u_firebase_uid
FROM work_editor_access AS a
LEFT JOIN work_editing_sessions AS s ON s.id = a.session_id
LEFT JOIN work_bases AS b ON b.id = s.basis_id
LEFT JOIN users AS u ON u.id = s.member_id
WHERE a.token_digest = :digest
  AND a.workspace_id = :workspace_id
  AND a.expires_at > :now
LIMIT 1
""")


_POSTGRES_GATE_ACCESS_AND_LOCK_SQL = text("""
/* editor_gate_ordered_shared_locks */
WITH lock_cfg AS MATERIALIZED (
    SELECT set_config('lock_timeout', '5000', true)
),
access_row AS MATERIALIZED (
    SELECT a.session_id AS session_id,
           a.workspace_id AS workspace_id,
           a.expires_at AS access_expires_at,
           s.id AS s_id,
           s.basis_id AS s_basis_id,
           s.member_id AS s_member_id,
           s.capture_policy AS s_capture_policy,
           s.revoked_at AS s_revoked_at,
           s.expires_at AS s_expires_at,
           b.id AS b_id,
           b.member_id AS b_member_id,
           b.team_id AS b_team_id,
           b.project_id AS b_project_id,
           b.task_id AS b_task_id,
           b.workspace_id AS b_workspace_id,
           b.source_generation AS b_source_generation,
           b.folder_path AS b_folder_path,
           b.binding_version AS b_binding_version,
           b.base_commit AS b_base_commit,
           b.policy_version AS b_policy_version,
           b.state AS b_state,
           u.id AS u_id,
           u.firebase_uid AS u_firebase_uid
    FROM work_editor_access AS a
    LEFT JOIN work_editing_sessions AS s ON s.id = a.session_id
    LEFT JOIN work_bases AS b ON b.id = s.basis_id
    LEFT JOIN users AS u ON u.id = s.member_id
    WHERE a.token_digest = :digest
      AND a.workspace_id = :workspace_id
      AND a.expires_at > :now
    LIMIT 1
),
actor_row AS MATERIALIZED (
    SELECT u.id
    FROM users AS u
    CROSS JOIN lock_cfg
    JOIN access_row AS ar ON u.id = ar.s_member_id
),
project_row AS MATERIALIZED (
    SELECT p.id, p.team_id
    FROM projects AS p
    JOIN access_row AS ar ON p.id = ar.b_project_id AND p.team_id = ar.b_team_id
    JOIN actor_row ON TRUE
    FOR SHARE OF p
),
project_order AS MATERIALIZED (
    SELECT count(*) AS completed FROM project_row
),
member_row AS MATERIALIZED (
    SELECT m.team_id, m.user_id
    FROM team_members AS m
    CROSS JOIN project_order
    JOIN access_row AS ar ON m.team_id = ar.b_team_id AND m.user_id = ar.s_member_id
    FOR SHARE OF m
),
member_order AS MATERIALIZED (
    SELECT count(*) AS completed FROM member_row
),
task_row AS MATERIALIZED (
    SELECT t.id, t.team_id, t.assignee_id
    FROM tasks AS t
    CROSS JOIN member_order
    JOIN access_row AS ar ON t.id = ar.b_task_id AND t.team_id = ar.b_team_id
    FOR SHARE OF t
),
task_order AS MATERIALIZED (
    SELECT count(*) AS completed FROM task_row
),
target_row AS MATERIALIZED (
    SELECT st.task_id, st.project_id, st.student_id, st.folder_path
    FROM task_submission_targets AS st
    CROSS JOIN task_order
    JOIN access_row AS ar ON st.task_id = ar.b_task_id
    FOR SHARE OF st
),
target_order AS MATERIALIZED (
    SELECT count(*) AS completed FROM target_row
),
revision_row AS MATERIALIZED (
    SELECT r.generation AS revision_generation
    FROM work_workspace_revisions AS r
    CROSS JOIN target_order
    JOIN access_row AS ar ON r.workspace_id = ar.b_workspace_id
)
SELECT ar.*,
       EXISTS(SELECT 1 FROM actor_row) AS actor_exists,
       project_row.id AS project_id,
       member_row.user_id AS member_user_id,
       task_row.id AS task_id,
       task_row.assignee_id AS task_assignee_id,
       target_row.task_id AS target_task_id,
       target_row.project_id AS target_project_id,
       target_row.student_id AS target_student_id,
       target_row.folder_path AS target_folder_path,
       revision_row.revision_generation AS revision_generation
FROM access_row AS ar
LEFT JOIN project_row ON TRUE
LEFT JOIN member_row ON TRUE
LEFT JOIN task_row ON TRUE
LEFT JOIN target_row ON TRUE
LEFT JOIN revision_row ON TRUE
""")


class PublicError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


class SafeRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def safe(request):
            try:
                if self.path.endswith(('/environment/local-export', '/environment/local-preview', '/environment/local-import')):
                    # ブラウザーの同一オリジン限定。本人認証・担当・セッションの検査は別途必須。
                    host = request.headers.get('host', '')
                    if (not re.fullmatch(r'(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?', host)
                            or request.headers.get('origin') != f'{request.url.scheme}://{host}'
                            or request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'):
                        raise PublicError(403, 'REVIEW_FORBIDDEN')
                if self.path.endswith(('/environment/local-preview', '/environment/local-import')):
                    # JSON展開前にも上限を設ける。圧縮・長さ不明の要求は受け付けない。
                    length = request.headers.get('content-length', '')
                    if (not length.isdecimal() or len(length) > 8 or int(length) > 12 * 1024**2
                            or request.headers.get('content-encoding', 'identity') != 'identity'
                            or request.headers.get('transfer-encoding')):
                        raise ReviewLimit()
                response = await original(request)
            except Exception as error:
                # 検証エラーに含まれる入力値やSQL/Gitの例外を画面へそのまま返さない。
                status, code = 503, 'REVIEW_SERVICE_UNAVAILABLE'
                if isinstance(error, PublicError):status, code = error.status, error.code
                elif isinstance(error, (RequestValidationError, ValidationError)):status, code = 422, 'INVALID_REQUEST'
                elif isinstance(error, TaskReviewError):status, code = 409, error.code
                elif isinstance(error, TargetForbidden):status, code = 403, 'REVIEW_FORBIDDEN'
                elif isinstance(error, TargetInvalid):status, code = 404, 'REVIEW_TARGET_NOT_FOUND'
                elif isinstance(error, (TargetConflict, StorageConflict, ReviewInvalid)):status, code = 409, 'REVIEW_EVIDENCE_CONFLICT'
                elif isinstance(error, ReviewLimit):status, code = 413, 'REVIEW_LIMIT_EXCEEDED'
                elif isinstance(error, HTTPException):
                    status = error.status_code
                    code = 'AUTHENTICATION_REQUIRED' if status == 401 else 'REVIEW_FORBIDDEN' if status == 403 else 'REVIEW_TARGET_NOT_FOUND' if status == 404 else 'REVIEW_REQUEST_REJECTED'
                response = JSONResponse(status_code=status, content={'detail': {'code': code}})
            response.headers['Cache-Control'] = 'no-store'
            return response
        return safe


def get_workspaces():
    return DeniedWorkspaces()


def get_review_sessions(db: Session = Depends(get_db)):
    from app.work_environment import SnapshotEditingSessions
    return SnapshotEditingSessions(db)


def get_task_review_service(db: Session = Depends(get_db), storage=Depends(get_project_storage),
                            workspaces=Depends(get_workspaces)):
    require_lifecycle(db)
    return TaskReviewService(db, storage, workspaces=workspaces)


def get_work_environment(service=Depends(get_task_review_service)):
    from app.work_environment import WorkEnvironment, SnapshotEditingSessions
    return WorkEnvironment(service, SnapshotEditingSessions(service.db))


def get_gateway_environment(runtime=Depends(get_work_environment)):
    """明示bootstrapではcookie gate用に認証依存を分離する。通常は既存runtime。"""
    return runtime


def require_current_editor_password(db, workspace_id, generation):
    """切替待ちの旧認証情報では、新規接続・継続leaseの両方を拒否する。"""
    pending = db.query(models.EditorPasswordSlot.id).filter_by(
        workspace_id=workspace_id, generation=generation, state='PENDING_RESET',
    ).first()
    if pending:
        raise PublicError(403, 'EDITOR_PASSWORD_UPDATE_PENDING')
    stopped = db.query(models.EditorPasswordRollout.operation_id).join(
        models.EditorPasswordSlot, models.EditorPasswordSlot.id == models.EditorPasswordRollout.slot_id,
    ).filter(models.EditorPasswordSlot.workspace_id == workspace_id,
             models.EditorPasswordSlot.generation == generation,
             models.EditorPasswordRollout.stopped_at.is_not(None)).first()
    if stopped:
        raise PublicError(403, 'EDITOR_CONNECTION_STOPPED')


def require_editor_available(db, workspace_id):
    from app.editor_availability import closed_editor_state
    if closed_editor_state(db, workspace_id) is not None:
        raise PublicError(403, 'EDITOR_CONNECTION_STOPPED')


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    submission_id: UUID
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    deletion_ids: list[UUID] = Field(default_factory=list, max_length=1000)
    previous_request_id: int | None = Field(default=None, gt=0)
    editing_session_id: UUID | None = None


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra='forbid')


class SnapshotCollectionInput(EmptyInput):
    """方式Cはdirtyの自己申告を受け取らない。用途はDBセッションから判定する。"""
    editing_session_id: UUID
    request_id: UUID
    permit: str = Field(min_length=43, max_length=43, pattern=r'^[A-Za-z0-9_-]{43}$', repr=False)


class HandoffPreviewInput(EmptyInput):
    previous_basis_id: UUID
    session_id: UUID


class LocalFile(EmptyInput):
    path: str = Field(max_length=512)
    content: str = Field(max_length=1024**2, repr=False)


class LocalPreviewInput(HandoffPreviewInput):
    export_id: UUID
    files: list[LocalFile] = Field(max_length=1000)
    deletions: list[str] = Field(max_length=1000)


class LocalImportInput(LocalPreviewInput):
    request_id: UUID
    handoff_digest: str = Field(pattern=r'^[0-9a-f]{64}$')


class EnvironmentInput(EmptyInput):
    request_id: UUID
    handoff_digest: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    previous_basis_id: UUID | None = None
    session_id: UUID | None = None


class EditorAccessInput(EmptyInput):
    session_id: UUID


class ConfirmedReview(ReviewInput):
    confirmation_id: UUID


class DeletionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    submission_id: UUID
    candidate_id: UUID
    confirmation_id: UUID


def arguments(payload):
    return dict(deletion_ids=[str(x) for x in payload.deletion_ids], previous_request_id=payload.previous_request_id)


def require_saved_session(service, sessions, actor, basis, source):
    """保存済み収集の証拠とは別に、現在の編集セッションを信頼済み検証器で確認する。"""
    target = lock_target(service.db, actor, basis.team_id, basis.project_id, basis.task_id)
    try:
        evidence = sessions.verify(target, source.editing_session_id, basis.source_generation)
        from app.submission_authorization import SnapshotSession
        if type(evidence) is SnapshotSession and (evidence.basis_id,evidence.workspace_id)!=(basis.id,basis.workspace_id):
            raise PublicError(403,'EDIT_SESSION_UNVERIFIED')
        if isinstance(evidence, VerifiedSession) and evidence.saved is False:
            raise PublicError(409, 'UNSAVED_CHANGES')
        # 同一対象・session・世代・有効期限も検査する。isDirtyのクライアント申告は使わない。
        class FixedEvidence:
            def verify(self, *args):return evidence
        check_session(FixedEvidence(), target, source.editing_session_id, basis.source_generation, int(time.time()))
        return evidence
    except PublicError:
        raise
    except Exception:
        raise PublicError(503, 'EDIT_SESSION_UNVERIFIED') from None


@contextmanager
def review_session(service, sessions, actor, basis, source, requested):
    if requested is None or str(requested)==source.editing_session_id:
        require_saved_session(service,sessions,actor,basis,source)
        yield None
        return
    resume=getattr(sessions,'resume_snapshot',None)
    if resume is None:raise PublicError(503,'EDIT_SESSION_UNVERIFIED')
    target=lock_target(service.db,actor,basis.team_id,basis.project_id,basis.task_id)
    with ExitStack() as stack:
        try:
            check=stack.enter_context(resume(target,actor,basis,source,str(requested)))
        except ProviderUnavailable:
            raise PublicError(503,'EDIT_SESSION_UNVERIFIED') from None
        def recheck():
            try:check()
            except ProviderUnavailable:
                raise PublicError(503,'EDIT_SESSION_UNVERIFIED') from None
        yield recheck


def create_task_review_router(member_resolver):
    router = APIRouter(route_class=SafeRoute)
    root = '/api/teams/{team_id}/projects/{project_id}/tasks/{task_id}/work-bases'

    @router.get('/api/teams/{team_id}/projects/{project_id}/change-requests/{request_id}/task-context')
    def review_task(team_id: int, project_id: int, request_id: int, user=Depends(member_resolver),
                    db: Session = Depends(get_db)):
        project = db.get(models.Project, project_id)
        change = db.get(models.ChangeRequest, request_id)
        if project is None or project.team_id != team_id or change is None or change.project_id != project_id:
            raise PublicError(404, 'REVIEW_TARGET_NOT_FOUND')
        conversion = db.query(models.TaskReviewConversion).filter_by(change_request_id=request_id).first()
        basis = db.get(models.WorkBasis, conversion.basis_id) if conversion else None
        task = db.get(models.Task, basis.task_id) if basis else None
        return {'task_id': basis.task_id if basis else None, 'task_title': task.title if task else None,
                'previous_request_id': conversion.previous_request_id if conversion else None}

    @router.get(root + '/environment')
    def environment(team_id: int, project_id: int, task_id: int, user=Depends(member_resolver),
                    runtime=Depends(get_work_environment)):
        return runtime.status(user, team_id, project_id, task_id)

    @router.post(root + '/environment/local-export')
    def local_export(team_id: int, project_id: int, task_id: int, payload: HandoffPreviewInput,
                     user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        from app.saved_work_handoff import prepare_handoff
        return prepare_handoff(runtime, user, team_id, project_id, task_id,
                               str(payload.previous_basis_id), str(payload.session_id), local=payload)

    @router.post(root + '/environment/local-preview')
    def local_preview(team_id: int, project_id: int, task_id: int, payload: LocalPreviewInput,
                      user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        from app.saved_work_handoff import prepare_handoff
        return prepare_handoff(runtime, user, team_id, project_id, task_id,
                               str(payload.previous_basis_id), str(payload.session_id), local=payload)

    @router.post(root + '/environment/local-import')
    def local_import(team_id: int, project_id: int, task_id: int, payload: LocalImportInput,
                     user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        from app.saved_work_handoff import prepare_handoff
        return prepare_handoff(runtime, user, team_id, project_id, task_id,
                               str(payload.previous_basis_id), str(payload.session_id),
                               str(payload.request_id), payload.handoff_digest, local=payload)

    @router.post(root + '/environment/handoff-preview')
    def handoff_preview(team_id: int, project_id: int, task_id: int, payload: HandoffPreviewInput,
                        user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        from app.saved_work_handoff import prepare_handoff
        return prepare_handoff(runtime, user, team_id, project_id, task_id,
                               str(payload.previous_basis_id), str(payload.session_id))

    @router.post(root + '/environment')
    def prepare_environment(team_id: int, project_id: int, task_id: int, payload: EnvironmentInput,
                            user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        if payload.handoff_digest is not None:
            from app.saved_work_handoff import prepare_handoff
            if not payload.previous_basis_id or not payload.session_id:
                raise PublicError(422, 'INVALID_REQUEST')
            return prepare_handoff(runtime, user, team_id, project_id, task_id,
                                   str(payload.previous_basis_id), str(payload.session_id),
                                   str(payload.request_id), payload.handoff_digest)
        return runtime.prepare(user, team_id, project_id, task_id, str(payload.request_id),
            str(payload.previous_basis_id) if payload.previous_basis_id else None,
            str(payload.session_id) if payload.session_id else None)

    @router.post(root + '/environment/requests/{request_id}/resume-initial')
    def resume_initial_environment(team_id: int, project_id: int, task_id: int, request_id: UUID,
                                   user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        return runtime.resume_initial_preparation(user, team_id, project_id, task_id, str(request_id))

    @router.get(root + '/environment/requests/{request_id}')
    def environment_result(team_id: int, project_id: int, task_id: int, request_id: UUID,
                           user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        db = runtime.service.db
        lock_target(db, user, team_id, project_id, task_id)
        row = db.query(models.WorkEnvironmentOperation).filter_by(member_id=user.id,
            team_id=team_id, project_id=project_id, task_id=task_id, request_id=str(request_id)).first()
        return runtime.inspect_operation(user,row) if row else {'outcome': 'UNKNOWN', 'state': 'UNKNOWN', 'request_id': str(request_id), 'basis_id': None}

    def scope(service, user, team, project, task, basis_id=None, *, read_only=False):
        require_lifecycle(service.db)
        if read_only:
            lock_target_readonly(service.db, user, team, project, task)
        else:
            lock_target(service.db, user, team, project, task)
        if basis_id is None:return None
        row = service.db.get(models.WorkBasis, str(basis_id), populate_existing=True)
        if row is None or (row.member_id, row.team_id, row.project_id, row.task_id) != (user.id, team, project, task):
            raise PublicError(404, 'WORK_BASIS_NOT_FOUND')
        return row

    def basis_public(row):
        return {'id': row.id, 'state': row.state, 'started_at': row.created_at,
                'base_version': row.base_commit, 'workspace_id': row.workspace_id,
                'source_generation': row.source_generation}

    def source_for(service, user, basis, sid):
        row = service.db.get(models.TaskSubmission, str(sid), populate_existing=True)
        if row is None or (row.student_id, row.team_id, row.project_id, row.task_id) != (user.id, basis.team_id, basis.project_id, basis.task_id):
            raise PublicError(404, 'COLLECTION_NOT_FOUND')
        return row

    @router.post(root, status_code=201)
    def start(team_id: int, project_id: int, task_id: int, payload: EmptyInput, user=Depends(member_resolver), service=Depends(get_task_review_service)):
        scope(service, user, team_id, project_id, task_id)
        # 新しい実ファイル初期化アダプターは受付を先行記録するenvironment入口に
        # 限定する。旧入口からrequest IDなしで初期化を繰り返せないようにする。
        if getattr(service.workspaces, 'initialize_from_snapshot', None) is not None:
            raise PublicError(409, 'ENVIRONMENT_REQUEST_REQUIRED')
        # 旧入口から最新版取得の保存状態検査を迂回させない。
        if service.db.query(models.WorkBasis).filter_by(member_id=user.id, project_id=project_id,
                task_id=task_id, state='ACTIVE').first():raise PublicError(409, 'WORK_BASIS_INACTIVE')
        return basis_public(service.start(user, team_id, project_id, task_id))

    @router.get(root + '/current')
    def current(team_id: int, project_id: int, task_id: int, user=Depends(member_resolver),
                runtime=Depends(get_work_environment)):
        service = runtime.service
        if (getattr(runtime.provisioner, 'enabled', False)
                and service.db.get(models.TaskSubmissionTarget, task_id, populate_existing=True) is None):
            require_lifecycle(service.db)
            runtime._verify_unconfigured_target_access(service.db, user, team_id, project_id, task_id)
            service.db.rollback()
            return {'basis': None}
        scope(service, user, team_id, project_id, task_id, read_only=True)
        rows = service.db.query(models.WorkBasis).filter_by(member_id=user.id, team_id=team_id, project_id=project_id, task_id=task_id).order_by(models.WorkBasis.created_at.desc()).all()
        result = {'basis': basis_public(rows[0]) if rows else None}
        service.db.rollback()
        return result

    @router.get(root + '/{basis_id}')
    def basis(team_id: int, project_id: int, task_id: int, basis_id: UUID, user=Depends(member_resolver), service=Depends(get_task_review_service)):
        return basis_public(scope(service, user, team_id, project_id, task_id, basis_id))

    @router.post(root + '/{basis_id}/editing-sessions', status_code=201)
    def editing_session(team_id: int, project_id: int, task_id: int, basis_id: UUID, payload: EmptyInput,
                        user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        basis = scope(runtime.service, user, team_id, project_id, task_id, basis_id)
        require_editor_available(runtime.service.db, basis.workspace_id)
        return runtime.sessions.open(user, basis)

    @router.post(root + '/{basis_id}/editing-sessions/{session_id}/revoke')
    def revoke_session(team_id: int, project_id: int, task_id: int, basis_id: UUID, session_id: UUID,
                       payload: EmptyInput, user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        basis = scope(runtime.service, user, team_id, project_id, task_id, basis_id)
        db = runtime.service.db
        row = db.get(models.WorkEditingSession, str(session_id), populate_existing=True)
        if row is None or row.basis_id != basis.id or row.member_id != user.id:raise PublicError(404, 'EDIT_SESSION_UNVERIFIED')
        if row.revoked_at is None:
            row.revoked_at = datetime.utcnow();db.commit()
        return {'session_id': row.id, 'state': 'REVOKED'}

    @router.post(root + '/{basis_id}/editor-access')
    def editor_access(team_id: int, project_id: int, task_id: int, basis_id: UUID,
                      payload: EditorAccessInput, response: Response, user=Depends(member_resolver),
                      runtime=Depends(get_work_environment)):
        import secrets
        from app.submissions import token_digest
        basis = scope(runtime.service, user, team_id, project_id, task_id, basis_id)
        if not runtime.editor_gateway:raise PublicError(503, 'EDITOR_GATEWAY_UNAVAILABLE')
        session = runtime.service.db.get(models.WorkEditingSession, str(payload.session_id))
        if session is None or session.basis_id != basis.id:raise PublicError(403, 'REVIEW_FORBIDDEN')
        target = lock_target(runtime.service.db, user, team_id, project_id, task_id)
        require_editor_available(runtime.service.db, basis.workspace_id)
        try:
            runtime.sessions.verify(target, session.id, basis.source_generation, prelocked_target=target)
        except EditorAuthenticationDenied:
            raise PublicError(401, 'AUTHENTICATION_REQUIRED') from None
        except EditorAuthorizationDenied:
            raise PublicError(403, 'REVIEW_FORBIDDEN') from None
        require_current_editor_password(runtime.service.db, basis.workspace_id, basis.source_generation)
        token = secrets.token_urlsafe(32)
        from datetime import timedelta
        now = datetime.utcnow()
        expires = min(session.expires_at, now + timedelta(seconds=60))
        # 継続WebSocketは接続時のCookieを保持する。新しいCookieの発行だけでは
        # 旧接続が60秒で切れるため、今回認可した同じsession/workspaceの有効な
        # leaseだけを同一transactionで更新する。期限切れは復活させず、別session・
        # 別workspaceへは触れない。各gateの現在認可・失効検査も引き続き必須。
        runtime.service.db.query(models.WorkEditorAccess).filter(
            models.WorkEditorAccess.session_id == session.id,
            models.WorkEditorAccess.workspace_id == basis.workspace_id,
            models.WorkEditorAccess.expires_at > now,
        ).update({models.WorkEditorAccess.expires_at: expires}, synchronize_session=False)
        runtime.service.db.add(models.WorkEditorAccess(token_digest=token_digest(token),
            session_id=session.id, workspace_id=basis.workspace_id, expires_at=expires))
        runtime.service.db.commit()
        path = '/code-server/' + basis.workspace_id + '/'
        # 平文capabilityはURL・応答JSONへ載せず、TLS前提のHttpOnly cookieだけに置く。
        response.set_cookie('work_editor_' + basis.workspace_id, token, secure=True, httponly=True,
            samesite='strict', path=path, max_age=60)
        return {'url': path, 'expires_at': expires}

    @router.post(root + '/{basis_id}/provision')
    def provision_basis(team_id: int, project_id: int, task_id: int, basis_id: UUID,
                        payload: EmptyInput | None = None,
                        user=Depends(member_resolver), runtime=Depends(get_work_environment)):
        basis = scope(runtime.service, user, team_id, project_id, task_id, basis_id)
        require_editor_available(runtime.service.db, basis.workspace_id)
        return runtime.provision_basis(user, basis, retry=True)

    async def _gate_admission(request: Request):
        gate = _get_gate_admission()
        priority = 0 if request.headers.get('x-editor-lease-probe') == '1' else 1
        waited_from = time.perf_counter()
        async with gate.slot(priority):
            wait_ms = (time.perf_counter() - waited_from) * 1000
            if wait_ms >= EDITOR_GATE_SLOW_LOG_MS:
                logging.getLogger(__name__).warning(
                    'Editor gate queue wait prio=%d wait_ms=%.1f', priority, wait_ms)
            yield

    @router.get('/api/editor-gateway/{workspace_id}')
    def editor_gate(workspace_id: UUID, request: Request, _slot=Depends(_gate_admission),
                    runtime=Depends(get_gateway_environment)):
        import re
        from app.submissions import token_digest
        started = time.perf_counter()
        connection_checkout_ms = capability_identity_ms = workspace_ms = 0.0
        stage = 'capability'
        outcome = 'denied'
        is_auth_request = (request.headers.get('x-editor-auth-request') == '1')
        try:
            if not runtime.editor_gateway:raise PublicError(503, 'EDITOR_GATEWAY_UNAVAILABLE')
            token = request.cookies.get('work_editor_' + str(workspace_id), '')
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):raise PublicError(401, 'AUTHENTICATION_REQUIRED')
            db = runtime.service.db
            checkout_started = time.perf_counter()
            db.connection()
            connection_checkout_ms = (time.perf_counter() - checkout_started) * 1000
            from app.work_environment import EditingSessions
            capability_started = time.perf_counter()
            is_editing_sessions = isinstance(runtime.sessions, EditingSessions)
            use_combined_pg = (
                is_editing_sessions
                and db.get_bind().dialect.name == 'postgresql'
                and getattr(runtime.sessions, 'target_locker', None) is lock_target_readonly
            )
            prelocked_target = None
            preloaded_revision = None
            try:
                if is_editing_sessions and db.get_bind().dialect.name == 'postgresql':
                    stage = 'capability_identity'
                    params = {
                        'digest': token_digest(token),
                        'workspace_id': str(workspace_id),
                        'now': datetime.utcnow(),
                    }
                    if use_combined_pg:
                        from app.db.prepared import ensure_prepared, execute_prepared
                        ensure_prepared(db, (
                            ('p1_gate_access_lock_v2', 'text, text, timestamp', _POSTGRES_GATE_ACCESS_AND_LOCK_SQL, ('digest', 'workspace_id', 'now')),
                        ))
                        mapped = execute_prepared(
                            db, 'p1_gate_access_lock_v2', _POSTGRES_GATE_ACCESS_AND_LOCK_SQL,
                            params, ('digest', 'workspace_id', 'now'), fallback_on_missing=True,
                        ).mappings().first()
                    else:
                        mapped = db.execute(_POSTGRES_GATE_ACCESS_SQL, params).mappings().first()
                    if mapped is None:
                        records = None
                    else:
                        access = SimpleNamespace(
                            session_id=mapped['session_id'],
                            workspace_id=mapped['workspace_id'],
                            expires_at=mapped['access_expires_at'],
                        )
                        session = SimpleNamespace(
                            id=mapped['s_id'],
                            basis_id=mapped['s_basis_id'],
                            member_id=mapped['s_member_id'],
                            capture_policy=mapped['s_capture_policy'],
                            revoked_at=mapped['s_revoked_at'],
                            expires_at=mapped['s_expires_at'],
                        ) if mapped['s_id'] is not None else None
                        basis = SimpleNamespace(
                            id=mapped['b_id'],
                            member_id=mapped['b_member_id'],
                            team_id=mapped['b_team_id'],
                            project_id=mapped['b_project_id'],
                            task_id=mapped['b_task_id'],
                            workspace_id=mapped['b_workspace_id'],
                            source_generation=mapped['b_source_generation'],
                            folder_path=mapped['b_folder_path'],
                            binding_version=mapped['b_binding_version'],
                            base_commit=mapped['b_base_commit'],
                            policy_version=mapped['b_policy_version'],
                            state=mapped['b_state'],
                        ) if mapped['b_id'] is not None else None
                        actor = models.User(id=mapped['u_id'], firebase_uid=mapped['u_firebase_uid']) if mapped['u_id'] is not None else None
                        records = (access, session, basis, actor)
                        if (use_combined_pg and session is not None and basis is not None
                                and actor is not None
                                and session.capture_policy == runtime.sessions.capture_policy
                                and session.revoked_at is None
                                and session.expires_at > params['now']
                                and basis.state == 'ACTIVE'
                                and basis.member_id == session.member_id
                                and basis.workspace_id == str(workspace_id)):
                            prelocked_target = validate_readonly_target_row(
                                mapped, basis.team_id, basis.project_id, basis.task_id, actor.id)
                            rev_gen = mapped['revision_generation']
                            preloaded_revision = SimpleNamespace(generation=rev_gen) if rev_gen is not None else None
                elif is_editing_sessions:
                    stage = 'capability_identity'
                    records = (db.query(models.WorkEditorAccess, models.WorkEditingSession,
                                         models.WorkBasis, models.User)
                               .outerjoin(models.WorkEditingSession,
                                          models.WorkEditingSession.id == models.WorkEditorAccess.session_id)
                               .outerjoin(models.WorkBasis,
                                          models.WorkBasis.id == models.WorkEditingSession.basis_id)
                               .outerjoin(models.User,
                                          models.User.id == models.WorkEditingSession.member_id)
                               .filter(models.WorkEditorAccess.token_digest == token_digest(token),
                                       models.WorkEditorAccess.workspace_id == str(workspace_id),
                                       models.WorkEditorAccess.expires_at > datetime.utcnow())
                               .populate_existing().first())
                else:
                    access = db.get(models.WorkEditorAccess, token_digest(token))
            finally:
                capability_identity_ms = (time.perf_counter() - capability_started) * 1000
            if is_editing_sessions:
                if records is None:
                    raise PublicError(401, 'AUTHENTICATION_REQUIRED')
                access, session, basis, actor = records
            elif (access is None or access.workspace_id != str(workspace_id)
                  or access.expires_at <= datetime.utcnow()):
                raise PublicError(401, 'AUTHENTICATION_REQUIRED')
            stage = 'workspace_authorization'
            workspace_started = time.perf_counter()
            try:
                if is_editing_sessions:
                    if records is not None:
                        kwargs = {'records': (session, basis, actor)}
                        if prelocked_target is not None:
                            kwargs['prelocked_target'] = prelocked_target
                            kwargs['preloaded_revision'] = preloaded_revision
                        runtime.sessions.verify_workspace(str(workspace_id), access.session_id, **kwargs)
                    else:
                        runtime.sessions.verify_workspace(str(workspace_id), access.session_id)
                else:
                    # 旧インターフェースの検証器には従来の入口側認可も適用する。
                    session = db.get(models.WorkEditingSession, access.session_id, populate_existing=True)
                    basis = db.get(models.WorkBasis, session.basis_id) if session else None
                    if basis is None or basis.workspace_id != str(workspace_id):raise PublicError(403, 'REVIEW_FORBIDDEN')
                    actor = db.get(models.User, session.member_id)
                    target = lock_target(db,actor,basis.team_id,basis.project_id,basis.task_id)
                    runtime.sessions.verify(target, session.id, basis.source_generation, prelocked_target=target)
                require_editor_available(db, str(workspace_id))
                require_current_editor_password(db, str(workspace_id), basis.source_generation)
            finally:
                workspace_ms = (time.perf_counter() - workspace_started) * 1000
            # auth_request専用の読取り。cookie更新・収集・復旧は行わない。
            outcome = 'authorized'
            return Response(status_code=204)
        except EditorAuthenticationDenied:
            if is_auth_request:
                raise PublicError(401, 'AUTHENTICATION_REQUIRED') from None
            raise
        except EditorAuthorizationDenied:
            if is_auth_request:
                raise PublicError(403, 'REVIEW_FORBIDDEN') from None
            raise
        except (TargetForbidden, TargetInvalid, TargetConflict):
            if is_auth_request:
                raise PublicError(403, 'REVIEW_FORBIDDEN') from None
            raise
        finally:
            total_ms = (time.perf_counter() - started) * 1000
            if getattr(runtime, '_owns_gateway_db', False):
                try:
                    runtime.service.db.close()
                except Exception:
                    pass
            logging.getLogger(__name__).log(
                logging.WARNING if total_ms >= EDITOR_GATE_SLOW_LOG_MS else logging.DEBUG,
                'Editor gate timing outcome=%s stage=%s connection_checkout_ms=%.1f '
                'capability_identity_ms=%.1f '
                'workspace_authorization_ms=%.1f total_ms=%.1f',
                outcome, stage, connection_checkout_ms, capability_identity_ms, workspace_ms,
                total_ms)

    @router.get(root + '/{basis_id}/deletion-candidates')
    def candidates(team_id: int, project_id: int, task_id: int, basis_id: UUID, user=Depends(member_resolver), service=Depends(get_task_review_service)):
        scope(service, user, team_id, project_id, task_id, basis_id)
        # blob OIDやモードは管理側の削除証拠だけに保存し、HTTPへは出さない。
        return {'candidates': [{'id': k, 'path': v['path']} for k, v in service.deletion_candidates(user, str(basis_id)).items()]}

    @router.get(root + '/{basis_id}/requests/{request_id}')
    def request_result(team_id: int, project_id: int, task_id: int, basis_id: UUID, request_id: UUID,
                       user=Depends(member_resolver), service=Depends(get_task_review_service)):
        # 応答喪失で収集IDを受信できなくても、同じ本人・タスク・基準から照会できる。
        # 未登録は未実行の証明にしない。GETから復旧・収集・基準失効更新を呼ばない。
        row = scope(service, user, team_id, project_id, task_id, basis_id)
        source = service.db.query(models.TaskSubmission).filter_by(student_id=user.id,
            team_id=team_id, project_id=project_id, task_id=task_id, request_id=str(request_id)).first()
        if source is None:
            return {'outcome': 'UNKNOWN', 'request_id': str(request_id), 'submission_id': None}
        bound = service.db.get(models.WorkCaptureBinding, source.id)
        if bound is None or bound.basis_id != row.id:raise PublicError(409, 'COLLECTION_BASIS_CONFLICT')
        return {'outcome': 'RECORDED', 'request_id': str(request_id), 'submission_id': source.id,
                **result_public(service, row, source, service.db.get(models.TaskReviewConversion, source.id))}

    @router.get(root + '/{basis_id}/confirmations/{confirmation_id}')
    def confirmation(team_id: int, project_id: int, task_id: int, basis_id: UUID, confirmation_id: UUID,
                     user=Depends(member_resolver), service=Depends(get_task_review_service)):
        basis = scope(service, user, team_id, project_id, task_id, basis_id)
        preview = service.db.get(models.WorkReviewPreview, str(confirmation_id))
        if preview is None or preview.basis_id != basis.id:raise PublicError(404, 'CONFIRMATION_NOT_FOUND')
        source_for(service, user, basis, preview.submission_id)
        converted = service.db.get(models.TaskReviewConversion, preview.submission_id)
        state = ('INACTIVE' if basis.state != 'ACTIVE' else 'CONSUMED' if converted else
                 'EXPIRED' if preview.expires_at <= datetime.utcnow() else 'AVAILABLE')
        return {'confirmation_id': preview.id, 'submission_id': preview.submission_id,
                'state': state, 'expires_at': preview.expires_at}

    @router.get(root + '/{basis_id}/deletion-intents')
    def deletion_evidence(team_id: int, project_id: int, task_id: int, basis_id: UUID, submission_id: UUID,
                          user=Depends(member_resolver), service=Depends(get_task_review_service)):
        basis = scope(service, user, team_id, project_id, task_id, basis_id)
        source_for(service, user, basis, submission_id)
        bound = service.db.get(models.WorkCaptureBinding, str(submission_id))
        if bound is None or bound.basis_id != basis.id:raise PublicError(404, 'COLLECTION_NOT_FOUND')
        rows = service.db.query(models.TaskDeletionIntent).filter_by(basis_id=basis.id,
            submission_id=str(submission_id), member_id=user.id).all()
        return {'intents': [{'id': d.id, 'path': d.path} for d in rows]}

    @router.post(root + '/{basis_id}/deletion-intents', status_code=201)
    def deletion(team_id: int, project_id: int, task_id: int, basis_id: UUID, payload: DeletionInput, user=Depends(member_resolver), service=Depends(get_task_review_service)):
        row = scope(service, user, team_id, project_id, task_id, basis_id)
        source_for(service, user, row, payload.submission_id)
        result = service.confirm_deletion(user, str(basis_id), str(payload.submission_id), str(payload.candidate_id), str(payload.confirmation_id))
        return {'deletion_id': result.id, 'path': result.path}

    @router.post(root + '/{basis_id}/collections', status_code=202)
    def collect(team_id: int, project_id: int, task_id: int, basis_id: UUID, payload: SubmissionRequest | SnapshotCollectionInput,
                user=Depends(member_resolver), service=Depends(get_task_review_service),
                sessions=Depends(get_review_sessions), provider=Depends(get_submission_provider)):
        row = scope(service, user, team_id, project_id, task_id, basis_id)
        with service.session_factory(row.project_id) as git:
            service._basis(git, user, row.id)
        # セッションは許可文字列とは独立して検証する。収集受付後、収集前に基準を固定する。
        from types import SimpleNamespace
        evidence = require_saved_session(service, sessions, user, row, SimpleNamespace(editing_session_id=str(payload.editing_session_id)))
        from app.submission_authorization import SnapshotSession
        if not isinstance(evidence, SnapshotSession):
            if isinstance(payload, SnapshotCollectionInput):raise PublicError(409, 'CAPTURE_POLICY_MISMATCH')
            if payload.has_unsaved_changes:raise PublicError(409, 'UNSAVED_CHANGES')
        existing = service.db.query(models.TaskSubmission).filter_by(student_id=user.id, task_id=task_id, request_id=str(payload.request_id)).first()
        if existing:
            binding = service.db.get(models.WorkCaptureBinding, existing.id)
            if binding is None or binding.basis_id != row.id:raise PublicError(409, 'COLLECTION_BASIS_CONFLICT')
        def failure(sid, error):
            from app.submission_collection import EmptyTaskCollection
            code = 'EMPTY_CAPTURE_UNSUPPORTED' if isinstance(error, EmptyTaskCollection) else 'COLLECTION_REVIEW_REQUIRED'
            service.db.add(models.WorkCollectionDiagnostic(submission_id=sid, code=code))
            service.db.commit()  # 本文・内部例外は記録せず固定分類だけを残す。
        def publish(sid):
            service.validate_collection_binding(user, row.id, sid)
            source = source_for(service, user, row, sid)
            require_saved_session(service, sessions, user, row, source)
        result, _ = submit(service.db, user, team_id, project_id, task_id, payload, provider,
                           before_collect=lambda sid: service.bind_collection(user, row.id, sid),
                           before_publish=publish, on_failure=failure)
        diagnostic = service.db.get(models.WorkCollectionDiagnostic, result['id'])
        return {'submission_id': result['id'], 'collection_state': result['state'], 'error_code': diagnostic.code if diagnostic else None}

    @router.post(root + '/{basis_id}/preview')
    def preview(team_id: int, project_id: int, task_id: int, basis_id: UUID, payload: ReviewInput,
                user=Depends(member_resolver), service=Depends(get_task_review_service), sessions=Depends(get_review_sessions)):
        row = scope(service, user, team_id, project_id, task_id, basis_id)
        source = source_for(service, user, row, payload.submission_id)
        with review_session(service,sessions,user,row,source,payload.editing_session_id) as check:
            return service.preview(user, row.id, source.id, payload.title, payload.description,
                                   authorization_check=check, **arguments(payload))

    @router.post(root + '/{basis_id}/change-request')
    def register(team_id: int, project_id: int, task_id: int, basis_id: UUID, payload: ConfirmedReview,
                 user=Depends(member_resolver), service=Depends(get_task_review_service), sessions=Depends(get_review_sessions)):
        row = scope(service, user, team_id, project_id, task_id, basis_id)
        source = source_for(service, user, row, payload.submission_id)
        with review_session(service,sessions,user,row,source,payload.editing_session_id) as check:
            converted = service.convert(user, row.id, source.id, payload.title, payload.description,
                                        confirmation_id=str(payload.confirmation_id), authorization_check=check, **arguments(payload))
            return result_public(service, row, source, converted)

    def result_public(service, row, source, converted):
        cr = service.db.get(models.ChangeRequest, converted.change_request_id) if converted and converted.change_request_id else None
        integration = service.db.get(models.ChangeRequestIntegration, cr.id) if cr else None
        diagnostic = service.db.get(models.WorkCollectionDiagnostic, source.id)
        with service.session_factory(row.project_id) as git:
            main_differs = git.read_ref(('heads','main')) not in (None,row.base_commit)
        return {'basis_state': row.state, 'collection_state': source.state,
                'conversion_state': converted.state if converted else 'NOT_REQUESTED',
                'change_request_id': cr.id if cr else None,
                'main_differs': main_differs,
                'error_code': diagnostic.code if diagnostic else None,
                'review_state': (cr.review.decision if cr.review else 'PENDING') if cr else None,
                'integration_state': (integration.status if integration else 'NOT_INTEGRATED') if cr else None,
                'review_required': source.state == 'REVIEW_REQUIRED' or (converted is not None and converted.state in ('PREPARED', 'REVIEW_REQUIRED'))}

    @router.get(root + '/{basis_id}/collections/{submission_id}')
    def result(team_id: int, project_id: int, task_id: int, basis_id: UUID, submission_id: UUID,
               user=Depends(member_resolver), service=Depends(get_task_review_service)):
        row = scope(service, user, team_id, project_id, task_id, basis_id)
        source = source_for(service, user, row, submission_id)
        bound = service.db.get(models.WorkCaptureBinding, source.id)
        if bound is None or bound.basis_id != row.id:raise PublicError(404, 'COLLECTION_NOT_FOUND')
        return result_public(service, row, source, service.db.get(models.TaskReviewConversion, source.id))

    return router
