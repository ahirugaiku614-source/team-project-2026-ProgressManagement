"""Phase 2: サーバー主導の自動作業環境プロビジョナーとレジストリ管理。

クライアント入力（ホスト名・URL・コンテナ名・パス・UID）は一切受け付けず、
サーバー管理下のDBとランタイムドライバーのみを用いて冪等・安全に配備する。
"""
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
import threading
import os
from uuid import UUID

from sqlalchemy import inspect, literal, text
from sqlalchemy.exc import IntegrityError

from app import models
from app.provisioner_rpc import (
    PersonalCredential,
    ProvisionedRuntime,
    validate_container_name,
    validate_internal_socket_path,
    validate_internal_upstream,
)
from app.submission_provider import ProviderUnavailable, ProvisionerTimeout
from app.task_review import TaskReviewError

_ACTIVE_PROVISION_STATES = ('PROVISIONING', 'READY')
_PROVISIONING_CAPACITY_LOCK_ID = 74290101
_SQLITE_RESERVATION_LOCK = threading.RLock()


def _canonical_uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ProviderUnavailable('Invalid workspace identifier')
    return value


def enrolled(db, member_id):
    # 018未適用の旧データベースと、鍵mountを失った既登録利用者を区別する。
    return (inspect(db.connection()).has_table(models.EditorPasswordAccount.__tablename__)
            and db.get(models.EditorPasswordAccount,member_id,populate_existing=True) is not None)


@dataclass(frozen=True)
class ProvisioningPolicy:
    max_per_member: int = 3
    max_total: int = 3
    editor_cpus: float = 2.0
    editor_memory_mb: int = 2048
    editor_pids_limit: int = 256
    collector_cpus: float = 1.0
    collector_memory_mb: int = 192
    collector_pids_limit: int = 32
    max_retained: int | None = field(default_factory=lambda: int(os.environ['EDITOR_MAX_RETAINED'])
                                     if 'EDITOR_MAX_RETAINED' in os.environ else None)

    def __post_init__(self):
        if self.max_retained is not None and not 1 <= self.max_retained <= 128:
            raise ValueError('Invalid retained environment capacity')
        if not (1 <= self.max_per_member <= 16) or not (self.max_per_member <= self.max_total <= 128):
            raise ValueError('Invalid provisioning capacity policy')
        if not (0.25 <= self.editor_cpus <= 8.0) or not (256 <= self.editor_memory_mb <= 8192):
            raise ValueError('Invalid editor resource policy')
        if not (0.25 <= self.collector_cpus <= 4.0) or not (64 <= self.collector_memory_mb <= 2048):
            raise ValueError('Invalid collector resource policy')


@dataclass(frozen=True)
class ProvisioningSpec:
    workspace_id: str
    basis_id: str
    member_id: int
    team_id: int
    project_id: int
    task_id: int
    source_generation: int
    editor_route_path: str
    editor_cpus: float
    editor_memory_mb: int
    editor_pids_limit: int
    collector_cpus: float
    collector_memory_mb: int
    collector_pids_limit: int
    read_only_root: bool = True
    cap_drop: tuple[str, ...] = ('ALL',)
    no_new_privileges: bool = True
    collector_network: str = 'none'
    collector_read_only: bool = True
    credential: PersonalCredential | None = None


class DeniedProvisioner:
    """既定のfail-closedプロビジョナー。明示設定なしでは自動配備を許可しない。"""
    enabled = False

    def provision(self, db, actor, basis, *, retry=False):
        raise ProviderUnavailable('Workspace provisioner is not connected')

    def retire(self, db, workspace_id):
        raise ProviderUnavailable('Workspace provisioner is not connected')

    def reconcile_on_startup(self, db):
        return {'reconciled': 0, 'failed': 0}

    def status_for_basis(self, db, basis, *, gateway_enabled=False):
        row = (db.query(models.WorkWorkspaceProvisioning)
               .filter_by(workspace_id=basis.workspace_id).first()
               if basis is not None else None)
        return _public_status(row, basis, gateway_enabled=gateway_enabled)


def _public_status(row, basis, *, gateway_enabled=False):
    if basis is None:
        return {
            'provisioning_state': 'NOT_PROVISIONED',
            'auto_connect_ready': False,
            'editor_path': None,
            'provisioning_reason': None,
        }
    if row is None:
        return {
            'provisioning_state': 'NOT_PROVISIONED',
            'auto_connect_ready': False,
            'editor_path': None,
            'provisioning_reason': None,
        }
    ready = (
        row.state == 'READY'
        and row.reservation_held
        and basis.state == 'ACTIVE'
        and bool(gateway_enabled)
        and row.editor_route_path == f'/code-server/{basis.workspace_id}/'
    )
    return {
        'provisioning_state': row.state,
        'auto_connect_ready': ready,
        'editor_path': row.editor_route_path if ready else None,
        'provisioning_reason': row.failure_code if row.state == 'FAILED' or row.failure_code == 'PROVISIONING_RESULT_UNKNOWN' else None,
    }


class WorkspaceProvisioner:
    """作業環境の冪等な自動配備、リソース上限管理、動的ルーティング同期、復旧を行う。"""
    enabled = True

    def __init__(self, driver, *, policy=None, socket_gateway=None, gateway_sync=None, clock=None, asynchronous=False):
        self.driver = driver
        self.policy = policy or ProvisioningPolicy()
        self.socket_gateway = socket_gateway
        self.gateway_sync = gateway_sync
        self.clock = clock or datetime.utcnow
        # 受付自体はDBへ永続化する。メモリのtaskが消えても未着手要求を再開できる。
        self.asynchronous = asynchronous

    def _build_spec(self, basis):
        workspace_id = _canonical_uuid(basis.workspace_id)
        basis_id = _canonical_uuid(basis.id)
        return ProvisioningSpec(
            workspace_id=workspace_id,
            basis_id=basis_id,
            member_id=basis.member_id,
            team_id=basis.team_id,
            project_id=basis.project_id,
            task_id=basis.task_id,
            source_generation=basis.source_generation,
            editor_route_path=f'/code-server/{workspace_id}/',
            editor_cpus=self.policy.editor_cpus,
            editor_memory_mb=self.policy.editor_memory_mb,
            editor_pids_limit=self.policy.editor_pids_limit,
            collector_cpus=self.policy.collector_cpus,
            collector_memory_mb=self.policy.collector_memory_mb,
            collector_pids_limit=self.policy.collector_pids_limit,
        )

    def _finalize_ready(self, db, row, basis, spec, runtime):
        if not isinstance(runtime, ProvisionedRuntime):
            raise ProviderUnavailable('Invalid provisioner runtime receipt')
        editor_upstream = validate_internal_upstream(runtime.editor_upstream, allowed_schemes=('ws', 'http'))
        collector_endpoint = validate_internal_socket_path(runtime.collector_endpoint)
        container_name = validate_container_name(runtime.container_name)
        ws_upstream = ('ws://' + editor_upstream.split('://', 1)[1]
                       if editor_upstream.startswith('http://') else editor_upstream)
        done_at = self.clock()
        row.state = 'READY'
        row.editor_route_path = spec.editor_route_path
        row.editor_upstream = ws_upstream
        row.collector_endpoint = collector_endpoint
        row.container_name = container_name
        row.failure_code = None
        row.ready_at = done_at
        row.updated_at = done_at
        db.commit()
        self._sync_routes(db, row.workspace_id, ws_upstream)

    def password_spec(self, db, spec, *, allocate_new, recovery_request=None):
        """Only QUEUED requests may consume a hash. LOOKUP carries public binding only."""
        slot = db.query(models.EditorPasswordSlot).filter_by(user_id=spec.member_id,
            workspace_id=spec.workspace_id,generation=spec.source_generation).one_or_none()
        if not allocate_new:
            if slot is None:
                if recovery_request is not None and enrolled(db, spec.member_id):
                    raise TaskReviewError('EDITOR_PASSWORD_TARGET_MISMATCH')
                return spec
            account = db.get(models.EditorPasswordAccount,spec.member_id,populate_existing=True)
            if (slot.state not in ('ASSIGNED','APPLIED') or account is None or account.version != slot.version):
                raise TaskReviewError('EDITOR_PASSWORD_VERSION_CONFLICT')
            from app.editor_password_store import deployment_version
            if recovery_request is not None:
                from app.editor_password_store import EditorPasswordError, assigned_recovery_hash
                try:
                    phc = assigned_recovery_hash(db, slot, recovery_request)
                except EditorPasswordError as exc:
                    raise TaskReviewError(exc.code) from None
                return replace(spec, credential=PersonalCredential(slot.request_id, slot.version, phc))
            return replace(spec, credential=PersonalCredential(slot.request_id, deployment_version(db, slot)))
        op = db.query(models.WorkEnvironmentOperation).filter_by(member_id=spec.member_id,
            team_id=spec.team_id,project_id=spec.project_id,task_id=spec.task_id,
            result_basis_id=spec.basis_id,state='CONFIRMED').one_or_none()
        if op is None:
            raise TaskReviewError('EDITOR_PASSWORD_TARGET_MISMATCH')
        from app.editor_password_store import allocate,load_key,EditorPasswordError
        try:
            version,phc = allocate(db,spec.member_id,spec.workspace_id,spec.source_generation,
                                   op.request_id,load_key(os.environ['EDITOR_PASSWORD_KEY_FILE']))
        except EditorPasswordError as exc:
            raise TaskReviewError(exc.code) from None
        return replace(spec,credential=PersonalCredential(op.request_id,version,phc))

    def _recover_provisioning(self, db, row, basis):
        if row.failure_code == 'PROVISIONING_RESULT_UNKNOWN':
            return
        if basis is None or basis.state != 'ACTIVE' or row.basis_id != basis.id:
            return
        if os.environ.get('EDITOR_PASSWORD_KEY_FILE') or enrolled(db,row.member_id):
            return
        if (self.clock() - row.updated_at).total_seconds() > 120:
            row.state = 'FAILED'
            row.failure_code = 'PROVISIONING_TIMEOUT'
            row.updated_at = self.clock()
            db.commit()
            return
        verify_fn = getattr(self.driver, 'verify_alive', None)
        if verify_fn is None:
            return
        try:
            if verify_fn(row):
                spec = self._build_spec(basis)
                runtime = self.driver.provision(spec)
                row = db.get(models.WorkWorkspaceProvisioning, spec.workspace_id, populate_existing=True)
                if row is not None and row.state == 'PROVISIONING':
                    self._finalize_ready(db, row, basis, spec, runtime)
        except Exception:
            db.rollback()
    def _sync_routes(self, db, workspace_id, editor_upstream):
        if self.socket_gateway is not None:
            self.socket_gateway.register_target(workspace_id, editor_upstream)
        if self.gateway_sync is not None:
            active_rows = (
                db.query(models.WorkWorkspaceProvisioning)
                .filter(models.WorkWorkspaceProvisioning.state == 'READY')
                .all()
            )
            self.gateway_sync(active_rows)

    @contextmanager
    def _capacity_reservation_lock(self, db):
        """上限確認とPROVISIONING予約をトランザクション内で直列化し、Docker起動前に解放する。"""
        dialect = db.bind.dialect.name if db.bind is not None else ''
        if dialect == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': _PROVISIONING_CAPACITY_LOCK_ID})
            yield
        elif dialect == 'sqlite':
            with _SQLITE_RESERVATION_LOCK:
                if not db.connection().connection.driver_connection.in_transaction:
                    db.execute(text('BEGIN IMMEDIATE'))
                yield
        else:
            yield

    def _existing_row_response(self, db, actor, basis, row, *, retry):
        if row.basis_id != _canonical_uuid(basis.id) or row.member_id != actor.id:
            raise ProviderUnavailable('Provisioning ownership mismatch')
        if row.state == 'READY':
            if row.editor_upstream:
                self._sync_routes(db, row.workspace_id, row.editor_upstream)
            return self.status_for_basis(db, basis, gateway_enabled=True)
        if row.state == 'PROVISIONING':
            return _public_status(row, basis, gateway_enabled=True)
        if row.state == 'RETIRED':
            raise TaskReviewError('PROVISIONING_RETIRED')
        if row.state == 'FAILED' and not retry:
            return _public_status(row, basis, gateway_enabled=True)
        return None

    def has_editor_capacity(self, db, member_id, *, excluding_workspace=None):
        row = models.WorkWorkspaceProvisioning
        active = db.query(row).filter(row.state.in_(_ACTIVE_PROVISION_STATES))
        if excluding_workspace is not None:
            active = active.filter(row.workspace_id != excluding_workspace)
        op = models.WorkEditorAvailability
        released = db.query(op.operation_id).filter(
            op.workspace_id == row.workspace_id, op.basis_id == row.basis_id,
            op.generation == row.source_generation, op.release_on_suspend, op.state == 'SUSPENDED',
        ).exists()
        held = active.filter((row.state == 'PROVISIONING') | row.reservation_held | ~released)
        return (held.count() < self.policy.max_total
                and held.filter(row.member_id == member_id).count() < self.policy.max_per_member)

    def _check_capacity(self, db, member_id, *, excluding_workspace=None):
        if not self.has_editor_capacity(db, member_id, excluding_workspace=excluding_workspace):
            raise TaskReviewError('PROVISIONING_CAPACITY_EXCEEDED')
        self.check_retained_capacity(db, excluding_workspace=excluding_workspace)

    def check_retained_capacity(self, db, *, excluding_workspace=None):
        # 配備前の作業基準、初期化中・結果不明も含め、単一スナップショットで数える。
        basis, row, op = models.WorkBasis, models.WorkWorkspaceProvisioning, models.WorkEnvironmentOperation
        retained = db.query(basis.workspace_id.label('ws')).union(db.query(row.workspace_id)).subquery()
        workspaces = db.query(literal('workspace'), retained.c.ws)
        if excluding_workspace is not None:
            workspaces = workspaces.filter(retained.c.ws != excluding_workspace)
        # 基準保存後から準備確定までの間も、結果基準と照合できる環境は一度だけ数える。
        recorded = db.query(basis.id).filter(
            basis.id == op.result_basis_id, basis.base_commit == op.base_commit,
            basis.member_id == op.member_id, basis.team_id == op.team_id,
            basis.project_id == op.project_id, basis.task_id == op.task_id,
        ).exists()
        pending = db.query(literal('pending'), op.id).filter(
            (op.state == 'PRE_RPC') | ((op.state == 'PROCESSING') & ~recorded))
        if workspaces.union_all(pending).count() >= (self.policy.max_retained or self.policy.max_total):
            raise TaskReviewError('PROVISIONING_RETAINED_CAPACITY_EXCEEDED')

    def provision(self, db, actor, basis, *, retry=False):
        if basis is None or basis.member_id != actor.id or basis.state != 'ACTIVE':
            raise TaskReviewError('WORK_BASIS_INACTIVE')
        spec = self._build_spec(basis)
        now = self.clock()
        queued_code = 'PROVISIONING_PASSWORD_QUEUED' if os.environ.get('EDITOR_PASSWORD_KEY_FILE') else 'PROVISIONING_QUEUED'
        row = db.get(models.WorkWorkspaceProvisioning, spec.workspace_id, populate_existing=True)
        if row is not None:
            early = self._existing_row_response(db, actor, basis, row, retry=retry)
            if early is not None:
                return early

        if not os.environ.get('EDITOR_PASSWORD_KEY_FILE') and enrolled(db,actor.id):
            raise TaskReviewError('EDITOR_PASSWORD_UNAVAILABLE')
        if os.environ.get('EDITOR_PASSWORD_KEY_FILE'):
            # The RPC checks deployment capability only. Runtime probes must still
            # succeed in the new Editor namespace before its password is installed.
            from app.editor_password_store import status
            configured = status(db, actor.id)
            if not configured['configured']:
                raise TaskReviewError('EDITOR_PASSWORD_SETUP_REQUIRED')
            if not configured['available']:
                raise TaskReviewError('EDITOR_PASSWORD_REFILL_REQUIRED')
            check = getattr(self.driver,'supports_personal_password',None)
            if not self.asynchronous or check is None or check(spec) is not True:
                raise TaskReviewError('EDITOR_PASSWORD_ROUTE_UNVERIFIED')

        with self._capacity_reservation_lock(db):
            row = db.get(models.WorkWorkspaceProvisioning, spec.workspace_id, populate_existing=True)
            if row is not None:
                try:
                    early = self._existing_row_response(db, actor, basis, row, retry=retry)
                except Exception:
                    db.rollback()
                    raise
                if early is not None:
                    db.rollback()
                    return early
                try:
                    self._check_capacity(db, actor.id, excluding_workspace=spec.workspace_id)
                except Exception:
                    db.rollback()
                    raise
                row.state = 'PROVISIONING'
                row.failure_code = queued_code if self.asynchronous else None
                row.updated_at = now
                db.commit()
            else:
                try:
                    self._check_capacity(db, actor.id, excluding_workspace=spec.workspace_id)
                except Exception:
                    db.rollback()
                    raise
                row = models.WorkWorkspaceProvisioning(
                    workspace_id=spec.workspace_id,
                    basis_id=spec.basis_id,
                    member_id=actor.id,
                    team_id=basis.team_id,
                    project_id=basis.project_id,
                    task_id=basis.task_id,
                    source_generation=basis.source_generation,
                    state='PROVISIONING',
                    editor_route_path=None,
                    failure_code=queued_code if self.asynchronous else None,
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    existing = db.get(models.WorkWorkspaceProvisioning, spec.workspace_id, populate_existing=True)
                    if existing is not None and existing.basis_id == spec.basis_id:
                        return _public_status(existing, basis, gateway_enabled=True)
                    raise TaskReviewError('PROVISIONING_CONFLICT') from None

        if self.asynchronous:
            return _public_status(row, basis, gateway_enabled=True)

        try:
            runtime = self.driver.provision(spec)
            row = db.get(models.WorkWorkspaceProvisioning, spec.workspace_id, populate_existing=True)
            self._finalize_ready(db, row, basis, spec, runtime)
            return _public_status(row, basis, gateway_enabled=True)
        except Exception as exc:
            db.rollback()
            row = db.get(models.WorkWorkspaceProvisioning, spec.workspace_id, populate_existing=True)
            if row is not None and row.state == 'PROVISIONING':
                if isinstance(exc, ProvisionerTimeout):
                    return _public_status(row, basis, gateway_enabled=True)
                row.state = 'FAILED'
                row.failure_code = exc.code if isinstance(exc, TaskReviewError) else 'PROVISIONING_UNAVAILABLE'
                row.updated_at = self.clock()
                db.commit()
            return _public_status(row, basis, gateway_enabled=True)

    def retire(self, db, workspace_id):
        """作業環境ランタイムと動的ルートを安全に停止し、DB記録や未提出ファイルは保全する。"""
        _canonical_uuid(workspace_id)
        row = db.query(models.WorkWorkspaceProvisioning).filter_by(
            workspace_id=workspace_id).populate_existing().with_for_update().one_or_none()
        if row is None:
            return None
        if row.state == 'RETIRED':
            return _public_status(row, None, gateway_enabled=False)
        from app.editor_availability import closed_editor_state
        if closed_editor_state(db, workspace_id) is not None:
            raise ProviderUnavailable('Editor availability operation prevents retirement')
        retire_fn = getattr(self.driver, 'retire', None)
        if retire_fn is not None:
            retire_fn(row)
        if self.socket_gateway is not None:
            self.socket_gateway.retire_target(workspace_id)
        now = self.clock()
        row.state = 'RETIRED'
        row.editor_route_path = None
        row.retired_at = now
        row.updated_at = now
        db.commit()
        if self.gateway_sync is not None:
            active_rows = (
                db.query(models.WorkWorkspaceProvisioning)
                .filter(models.WorkWorkspaceProvisioning.state == 'READY')
                .all()
            )
            self.gateway_sync(active_rows)
        return {'provisioning_state': 'RETIRED', 'auto_connect_ready': False, 'editor_path': None, 'provisioning_reason': None}

    def reconcile_on_startup(self, db):
        """再起動時に途中のPROVISIONINGを安全にFAILED化し、READY環境の動的ルートを再同期する。"""
        now = self.clock()
        if self.asynchronous:
            # 起動時もDockerへ再配備しない。UNKNOWNを失敗へ推測で確定しない。
            # READYの既存経路だけを再登録し、未完了分は永続runnerへ引き継ぐ。
            db.query(models.WorkWorkspaceProvisioning).filter_by(state='PROVISIONING',failure_code=None).update(
                {'failure_code':'PROVISIONING_RESULT_UNKNOWN'},synchronize_session=False)
            ready=db.query(models.WorkWorkspaceProvisioning).filter_by(state='READY').all()
            count=0
            from app.editor_availability import closed_editor_state
            for row in ready:
                if not row.reservation_held or closed_editor_state(db, row.workspace_id) is not None:
                    continue
                basis=db.get(models.WorkBasis,row.basis_id)
                if basis is not None and basis.state=='ACTIVE' and row.editor_upstream:
                    self._sync_routes(db,row.workspace_id,row.editor_upstream);count+=1
            db.commit()
            return {'reconciled':count,'failed':0}
        interrupted = (
            db.query(models.WorkWorkspaceProvisioning)
            .filter(models.WorkWorkspaceProvisioning.state == 'PROVISIONING')
            .all()
        )
        failed_count = 0
        for row in interrupted:
            if self.asynchronous or row.failure_code == 'PROVISIONING_RESULT_UNKNOWN':
                # 着手済み要求の成功/失敗は推測しない。管理workerが既存証拠を照会する。
                continue
            row.state = 'FAILED'
            row.failure_code = 'PROVISIONING_INTERRUPTED'
            row.updated_at = now
            failed_count += 1
        ready_rows = (
            db.query(models.WorkWorkspaceProvisioning)
            .filter(models.WorkWorkspaceProvisioning.state == 'READY')
            .all()
        )
        reconciled_count = 0
        verify_fn = getattr(self.driver, 'verify_alive', None)
        alive_rows = []
        for row in ready_rows:
            from app.editor_availability import closed_editor_state
            if not row.reservation_held or closed_editor_state(db, row.workspace_id) is not None:
                continue
            basis = db.get(models.WorkBasis, row.basis_id)
            if basis is None or basis.state != 'ACTIVE':
                continue
            alive = True if verify_fn is None else bool(verify_fn(row))
            if alive and row.editor_upstream:
                if self.socket_gateway is not None:
                    self.socket_gateway.register_target(row.workspace_id, row.editor_upstream)
                alive_rows.append(row)
                reconciled_count += 1
            else:
                row.state = 'FAILED'
                row.failure_code = 'PROVISIONING_UNAVAILABLE'
                row.updated_at = now
                failed_count += 1
        db.commit()
        if self.gateway_sync is not None:
            self.gateway_sync(alive_rows)
        return {'reconciled': reconciled_count, 'failed': failed_count}

    def status_for_basis(self, db, basis, *, gateway_enabled=False):
        row = (db.query(models.WorkWorkspaceProvisioning)
               .filter_by(workspace_id=basis.workspace_id).first()
               if basis is not None else None)
        if row is not None and row.state == 'PROVISIONING' and not self.asynchronous:
            self._recover_provisioning(db, row, basis)
            row = db.get(models.WorkWorkspaceProvisioning, row.workspace_id, populate_existing=True)
        result = _public_status(row, basis, gateway_enabled=gateway_enabled)
        if row is not None and row.state == 'READY' and not row.reservation_held:
            result.update(auto_connect_ready=False, editor_path=None,
                          resume_capacity=self.has_editor_capacity(db, row.member_id))
        if row is not None and row.state == 'READY' and (os.environ.get('EDITOR_PASSWORD_KEY_FILE') or enrolled(db,basis.member_id)):
            from app.editor_password_store import application_state
            result['editor_password_application'] = application_state(
                db,basis.member_id,basis.workspace_id,basis.source_generation)
        return result
