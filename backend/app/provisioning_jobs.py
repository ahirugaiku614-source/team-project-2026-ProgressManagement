"""既存配備台帳を用いる永続ジョブ実行。HTTP/GETからDocker処理を実行しない。"""
from contextlib import contextmanager
import threading
import logging
import os
from sqlalchemy import text
from app import models
from app.submissions import lock_target_readonly
from app.provisioner_rpc import ProvisionedRuntime,validate_internal_upstream,validate_internal_socket_path,validate_container_name
from app.submission_scope import TargetForbidden,TargetInvalid,TargetConflict
from app.task_review import TaskReviewError

QUEUED='PROVISIONING_QUEUED'
PASSWORD_QUEUED='PROVISIONING_PASSWORD_QUEUED'
IN_FLIGHT='PROVISIONING_IN_FLIGHT'
UNKNOWN='PROVISIONING_RESULT_UNKNOWN'
_local_lock=threading.Lock()
_execution_lock=74290102

class AuthorizationDenied(Exception):
    """既存DB証拠で権限・対象の不一致を確認できた場合だけに使う。"""


@contextmanager
def execution_lock(db):
    """別processも含め、遅いDocker配備は全体で一件に制限する。

    PostgreSQLのsession advisory lockだけを保持し、行ロックのtransactionは
    RPC前に終了する。HTTP認可用の行を長時間ロックしない。
    """
    if db.get_bind().dialect.name=='postgresql':
        with db.get_bind().connect() as conn:
            acquired=False
            try:
                acquired=bool(conn.execute(text('SELECT pg_try_advisory_lock(:key)'),{'key':_execution_lock}).scalar())
                conn.commit()
                yield acquired
            except Exception:
                # session lockはrollbackだけでは消えない。取得/応答が不明な接続を
                # poolへ戻さず破棄し、別runnerが永久に待つことを防ぐ。
                conn.invalidate()
                raise
            finally:
                if acquired and not conn.invalidated:
                    try:
                        released=conn.execute(text('SELECT pg_advisory_unlock(:key)'),{'key':_execution_lock}).scalar()
                        if released is not True:raise RuntimeError('Provisioning lock release unknown')
                        conn.commit()
                    except Exception:
                        conn.invalidate()
                        raise
    else:
        acquired=_local_lock.acquire(blocking=False)
        try:yield acquired
        finally:
            if acquired:_local_lock.release()


def _authorized(db,row):
    basis=db.get(models.WorkBasis,row.basis_id,populate_existing=True)
    actor=db.get(models.User,row.member_id,populate_existing=True)
    if basis is None or actor is None or basis.state!='ACTIVE':raise AuthorizationDenied()
    fields=('workspace_id','member_id','team_id','project_id','task_id','source_generation')
    if any(getattr(row,k)!=getattr(basis,k) for k in fields):raise AuthorizationDenied()
    # 認可対象を変更しない検査には共有ロックを使う。所属・担当などのUPDATE/DELETEは
    # commitまで防ぎ、WebSocket認可との読取り同士の競合だけを避ける。
    # 配備台帳の状態遷移は下の同一識別情報・状態による条件付きUPDATEで保護する。
    target=lock_target_readonly(db,actor,row.team_id,row.project_id,row.task_id)
    # ロック待ちの間に失効triggerが確定した場合も、先に読んだORM状態で進めない。
    # 共有ロック版はexpire_allをしないため、基準の状態・対応を明示的に再取得する。
    basis=db.get(models.WorkBasis,row.basis_id,populate_existing=True)
    if basis is None or basis.state!='ACTIVE':raise AuthorizationDenied()
    if any(getattr(row,k)!=getattr(basis,k) for k in fields):raise AuthorizationDenied()
    if target.folder_path!=basis.folder_path:raise AuthorizationDenied()
    revision=db.get(models.WorkWorkspaceRevision,row.workspace_id,populate_existing=True)
    if revision is None or revision.generation!=row.source_generation:raise AuthorizationDenied()
    return basis


def require_original_request(db, row, request_id):
    operation = db.query(models.WorkEnvironmentOperation).filter_by(
        request_id=request_id, member_id=row.member_id, team_id=row.team_id,
        project_id=row.project_id, task_id=row.task_id, result_basis_id=row.basis_id,
        state='CONFIRMED').one_or_none()
    if operation is None or row.state != 'PROVISIONING' or row.failure_code != UNKNOWN:
        raise AuthorizationDenied()


def process_one(provisioner,db,*,stop_requested=lambda:False, recovery=None):
    """一件だけ進める。着手後の例外や応答喪失ではPROVISIONを再送しない。"""
    with execution_lock(db) as acquired:
        if not acquired or stop_requested():return False
        rows=db.query(models.WorkWorkspaceProvisioning).filter_by(state='PROVISIONING').filter(
            ~db.query(models.Team.id).filter(models.Team.id == models.WorkWorkspaceProvisioning.team_id,
                                             models.Team.deleting.is_(True)).exists())
        if recovery is not None:
            workspace, request_id = recovery
            row = rows.filter_by(workspace_id=workspace, failure_code=UNKNOWN).one_or_none()
            if row is not None:
                require_original_request(db, row, request_id)
        else:
            row=rows.filter(models.WorkWorkspaceProvisioning.failure_code.in_((QUEUED,PASSWORD_QUEUED))).order_by(models.WorkWorkspaceProvisioning.created_at).first()
            if row is None:
                row=rows.filter(models.WorkWorkspaceProvisioning.failure_code.in_((IN_FLIGHT,UNKNOWN))).order_by(models.WorkWorkspaceProvisioning.updated_at).first()
        if row is None:return False
        workspace=row.workspace_id;phase=row.failure_code
        queued = phase in (QUEUED, PASSWORD_QUEUED)
        identity={k:getattr(row,k) for k in ('workspace_id','basis_id','member_id','team_id','project_id','task_id','source_generation')}
        try:
            basis=_authorized(db,row);spec=provisioner._build_spec(basis)
            from app.workspace_provisioner import enrolled
            if phase == QUEUED and enrolled(db,row.member_id):
                raise TaskReviewError('EDITOR_PASSWORD_ROUTE_UNVERIFIED')
            if phase == PASSWORD_QUEUED and not os.environ.get('EDITOR_PASSWORD_KEY_FILE'):
                raise TaskReviewError('EDITOR_PASSWORD_UNAVAILABLE')
            if phase == PASSWORD_QUEUED or (not queued and (os.environ.get('EDITOR_PASSWORD_KEY_FILE') or enrolled(db,row.member_id))):
                spec=provisioner.password_spec(db,spec,allocate_new=phase==PASSWORD_QUEUED)
        except TaskReviewError as exc:
            db.rollback()
            if queued:
                rows.filter_by(**identity,failure_code=phase).update(
                    {'state':'FAILED','failure_code':exc.code},synchronize_session=False)
                db.commit()
            return False
        except (AuthorizationDenied,TargetForbidden,TargetInvalid,TargetConflict):
            db.rollback()
            if queued:
                db.query(models.WorkWorkspaceProvisioning).filter_by(**identity,state='PROVISIONING',failure_code=phase).update({'state':'FAILED','failure_code':'PROVISIONING_AUTHORIZATION_REVOKED'},synchronize_session=False)
                db.commit()
            else:
                db.query(models.WorkWorkspaceProvisioning).filter_by(**identity,state='PROVISIONING',failure_code=phase).update(
                    {'failure_code':UNKNOWN,'updated_at':provisioner.clock()},synchronize_session=False)
                db.commit()
            return False
        if queued:
            if stop_requested():db.rollback();return False
            changed=db.query(models.WorkWorkspaceProvisioning).filter_by(**identity,state='PROVISIONING',failure_code=phase).update({'failure_code':IN_FLIGHT,'updated_at':provisioner.clock()},synchronize_session=False)
            if changed!=1:
                db.rollback()
                return False
            db.commit()  # 応答喪失時も、次回はIN_FLIGHTの読取り照合だけになる。
        else:
            db.commit()
        try:
            if stop_requested():return False
            if queued:
                runtime=provisioner.driver.provision(spec)
                if spec.credential is not None:
                    from dataclasses import replace
                    spec = replace(spec,credential=replace(spec.credential,phc=None))
                    if provisioner.driver.lookup(spec) != runtime:
                        raise ValueError('Personal credential activation was not confirmed')
            else:
                if recovery is not None:
                    provisioner.driver.recover(spec, request_id)
                lookup=getattr(provisioner.driver,'lookup',None)
                runtime=lookup(spec) if lookup else None
            if runtime is None:raise ValueError('Provisioning evidence unavailable')
            if not isinstance(runtime,ProvisionedRuntime):raise ValueError('Invalid runtime evidence')
            validate_internal_upstream(runtime.editor_upstream)
            validate_internal_socket_path(runtime.collector_endpoint)
            validate_container_name(runtime.container_name)
            db.expire_all();row=db.get(models.WorkWorkspaceProvisioning,workspace,populate_existing=True)
            basis=_authorized(db,row)
            if recovery is not None:
                require_original_request(db, row, request_id)
            binding={k:getattr(spec,k) for k in ('workspace_id','basis_id','member_id','team_id','project_id','task_id','source_generation')}
            if any(getattr(row,k)!=v for k,v in binding.items()):raise AuthorizationDenied()
            # 終了/別処理の確定結果を、古いORM状態で上書きしない。
            if spec.credential is not None:
                from app.editor_password_store import mark_applied
                mark_applied(db, row.member_id,workspace,row.source_generation,
                             spec.credential.request_id,spec.credential.version)
            changed=db.query(models.WorkWorkspaceProvisioning).filter_by(**binding,state='PROVISIONING',failure_code=IN_FLIGHT if queued else phase).update({
                'state':'READY','failure_code':None,'editor_route_path':spec.editor_route_path,
                'editor_upstream':runtime.editor_upstream,'collector_endpoint':runtime.collector_endpoint,
                'container_name':runtime.container_name,'ready_at':provisioner.clock(),'updated_at':provisioner.clock()},synchronize_session=False)
            if changed!=1:
                db.rollback()
                return False
            db.commit()
            if changed==1:provisioner._sync_routes(db,workspace,runtime.editor_upstream)
            return changed==1
        except Exception:
            db.rollback()
            db.query(models.WorkWorkspaceProvisioning).filter_by(**identity,state='PROVISIONING',failure_code=IN_FLIGHT if queued else phase).update({'failure_code':UNKNOWN,'updated_at':provisioner.clock()},synchronize_session=False)
            db.commit()
            return False


class ProvisioningRunner:
    """threadは実行器だけ。要求の所有権・状態は既存DBに保持する。"""
    def __init__(self,provisioner,session_factory):
        self.provisioner=provisioner;self.session_factory=session_factory;self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,name='durable-provisioning',daemon=True)
    def run(self):
        from app.team_cleanup import process_cleanup
        while not self.stop.is_set():
            try:
                if self.provisioner is not None:
                    with self.session_factory() as db:
                        process_one(self.provisioner, db, stop_requested=self.stop.is_set)
                if not self.stop.is_set():
                    with self.session_factory() as db:
                        process_cleanup(db, self.provisioner)
            except Exception as error:
                # 生例外・認証情報は出力せず、永続台帳を成功/失敗へ推測で書き換えない。
                logging.getLogger(__name__).warning('配備ジョブの確認を保留しました (%s)',type(error).__name__)
            self.stop.wait(1)
    def start(self):self.thread.start()
    def close(self):
        self.stop.set();self.thread.join(timeout=1)
        # 実行中のRPCを再送しない。process終了時もIN_FLIGHTを保持する。
