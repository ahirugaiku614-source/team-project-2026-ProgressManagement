"""管理側の作業環境・編集セッション境界。既定では実接続を拒否する。

ブラウザーや利用者が変更できる拡張は認証局ではない。保存状態の証明は、
管理者が接続する独立したauthorityからだけ取得する。Linuxでの実証前に
環境変数やHTTP入力を根拠として検証器を有効化する機能は持たない。
"""
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import time
from uuid import uuid4

from app import models
from app.submissions import lock_target, lock_target_readonly
from app.submission_scope import SubmissionTarget
from app.submission_authorization import VerifiedSession
from app.submission_provider import (
    EditorAuthenticationDenied,
    EditorAuthorizationDenied,
    ProviderUnavailable,
)
from app.task_review import TaskReviewError
from sqlalchemy.exc import IntegrityError


class DeniedAuthority:
    """実エディターの認証と全ウィンドウの保存状態は未接続。常に拒否する。"""
    def inspect(self, *args):
        raise ProviderUnavailable('Trusted editor authority is not connected')


@dataclass(frozen=True)
class EditorAttestation:
    session_id: str
    basis_id: str
    workspace_id: str
    source_generation: int
    challenge: str
    issued_at: int
    expires_at: int
    saved: bool
    exclusive_editor: bool


from types import SimpleNamespace
from sqlalchemy import text

_POSTGRES_REFRESH_SESSION_SQL = text("""
SELECT s.id AS session_id,
       s.basis_id AS session_basis_id,
       s.member_id AS session_member_id,
       s.capture_policy AS session_capture_policy,
       s.revoked_at AS session_revoked_at,
       s.expires_at AS session_expires_at,
       b.id AS basis_id,
       b.state AS basis_state,
       b.member_id AS basis_member_id,
       b.workspace_id AS basis_workspace_id,
       b.source_generation AS basis_source_generation,
       b.folder_path AS basis_folder_path,
       r.generation AS revision_generation
FROM work_editing_sessions AS s
LEFT JOIN work_bases AS b ON s.basis_id = b.id
LEFT JOIN work_workspace_revisions AS r ON r.workspace_id = b.workspace_id
WHERE s.id = :session_id
""")


_UNSET = object()


class EditingSessions:
    capture_policy = 'EDITOR_SAVED_V1'
    def __init__(self, db, authority=None, clock=time.time):
        self.db = db
        self.authority = authority or DeniedAuthority()
        self.clock = clock
        # 通常の収集・提出・session発行は従来の排他ロック。読取りgateの構築時だけ
        # 管理側が共有ロック関数を設定し、本人・現在認可の検査内容は変えない。
        self.target_locker = lock_target

    def verify(self, target, session_id, generation, *, prelocked_target=None):
        row, basis = self.identity(target, session_id, generation, prelocked_target=prelocked_target)
        return self._verify_records(target, row, basis, generation)

    def verify_workspace(self, workspace_id, session_id, *, records=None, prelocked_target=None, preloaded_revision=_UNSET):
        target, row, basis = (
            self.identity_for_workspace(workspace_id, session_id)
            if records is None else
            self._identity_for_workspace_records(
                workspace_id, session_id, records, prelocked_target=prelocked_target,
                preloaded_revision=preloaded_revision)
        )
        return self._verify_records(target, row, basis, basis.source_generation)

    def _verify_records(self, target, row, basis, generation):
        now = int(self.clock())
        challenge = str(uuid4())
        proof = self.authority.inspect(row.id, basis, challenge)
        now = int(self.clock())
        if (not isinstance(proof, EditorAttestation)
                or (proof.session_id, proof.basis_id, proof.workspace_id, proof.source_generation, proof.challenge)
                != (row.id, basis.id, basis.workspace_id, generation, challenge)
                or type(proof.source_generation) is not int
                or type(proof.issued_at) is not int or type(proof.expires_at) is not int
                or not proof.issued_at <= now < proof.expires_at <= proof.issued_at + 30
                or row.expires_at <= datetime.utcfromtimestamp(now)
                or proof.exclusive_editor is not True or type(proof.saved) is not bool):
            raise ProviderUnavailable('Editing attestation unavailable')
        return VerifiedSession(target, row.id, generation, min(proof.expires_at,
            int(row.expires_at.replace(tzinfo=timezone.utc).timestamp())), proof.saved)

    def identity(self, target, session_id, generation, *, prelocked_target=None):
        """両方式で同じ本人・対象・世代・期限・失効を確認する。dirtyとは別の契約。"""
        row, basis = self._identity_records(session_id)
        return self._validate_identity(target, row, basis, generation, prelocked_target=prelocked_target)

    def identity_for_workspace(self, workspace_id, session_id):
        records = (self.db.query(models.WorkEditingSession, models.WorkBasis, models.User)
                   .outerjoin(models.WorkBasis, models.WorkEditingSession.basis_id == models.WorkBasis.id)
                   .outerjoin(models.User, models.WorkEditingSession.member_id == models.User.id)
                   .filter(models.WorkEditingSession.id == session_id)
                   .populate_existing().first())
        return self._identity_for_workspace_records(workspace_id, session_id, records)

    def _identity_for_workspace_records(self, workspace_id, session_id, records, *, prelocked_target=None, preloaded_revision=_UNSET):
        if records is None:
            raise EditorAuthenticationDenied('Editing session unavailable')
        row, basis, actor = records
        now = int(self.clock())
        if (row is None or row.id != session_id or row.capture_policy != self.capture_policy
                or row.revoked_at is not None or row.expires_at <= datetime.utcfromtimestamp(now)):
            raise EditorAuthenticationDenied('Editing session unavailable')
        if basis is None:
            raise EditorAuthorizationDenied('Editing basis unavailable')
        if basis.workspace_id != workspace_id:
            raise EditorAuthorizationDenied('Editing workspace unavailable')
        if actor is None:
            raise EditorAuthorizationDenied('Editing basis unavailable')
        target = SubmissionTarget(basis.team_id, basis.project_id, basis.task_id,
                                  basis.member_id, basis.folder_path)
        row, basis = self._validate_identity(
            target, row, basis, basis.source_generation, actor,
            prelocked_target=prelocked_target, preloaded_revision=preloaded_revision)
        if basis.workspace_id != workspace_id:
            raise EditorAuthorizationDenied('Editing workspace unavailable')
        return target, row, basis

    def _identity_records(self, session_id):
        records = (self.db.query(models.WorkEditingSession, models.WorkBasis)
                   .outerjoin(models.WorkBasis, models.WorkEditingSession.basis_id == models.WorkBasis.id)
                   .filter(models.WorkEditingSession.id == session_id)
                   .populate_existing().first())
        if records is None:
            raise EditorAuthenticationDenied('Editing session unavailable')
        row, basis = records
        now = int(self.clock())
        if (row is None or row.capture_policy != self.capture_policy
                or row.revoked_at is not None or row.expires_at <= datetime.utcfromtimestamp(now)):
            raise EditorAuthenticationDenied('Editing session unavailable')
        if basis is None:
            raise EditorAuthorizationDenied('Editing basis unavailable')
        return row, basis

    def _validate_identity(self, target, row, basis, generation, actor=None, *, prelocked_target=None, preloaded_revision=_UNSET):
        if actor is None:
            actor = self.db.get(models.User, row.member_id)
        if basis is None or actor is None or basis.state != 'ACTIVE' or basis.member_id != row.member_id:
            raise EditorAuthorizationDenied('Editing basis unavailable')
        target_lock_started = time.perf_counter()
        current = (
            prelocked_target
            if prelocked_target is not None else
            self.target_locker(self.db, actor, basis.team_id, basis.project_id, basis.task_id)
        )
        target_lock_ms = (time.perf_counter() - target_lock_started) * 1000
        refresh_started = time.perf_counter()
        if prelocked_target is not None and preloaded_revision is not _UNSET:
            revision = preloaded_revision
        elif self.db.get_bind().dialect.name == 'postgresql':
            from app.db.prepared import execute_prepared
            mapped = execute_prepared(
                self.db,
                'p1_refresh_session_v1',
                _POSTGRES_REFRESH_SESSION_SQL,
                {'session_id': row.id},
                ('session_id',),
                fallback_on_missing=True,
            ).mappings().first()
            refresh_ms = (time.perf_counter() - refresh_started) * 1000
            if max(target_lock_ms, refresh_ms) >= 100:
                logging.getLogger(__name__).warning(
                    'Editor identity database substage target_lock_ms=%.1f refresh_ms=%.1f',
                    target_lock_ms, refresh_ms)
            if mapped is None:
                raise EditorAuthenticationDenied('Editing session unavailable')
            if mapped['basis_id'] is None:
                raise EditorAuthorizationDenied('Editing basis unavailable')
            row = SimpleNamespace(
                id=mapped['session_id'],
                basis_id=mapped['session_basis_id'],
                member_id=mapped['session_member_id'],
                capture_policy=mapped['session_capture_policy'],
                revoked_at=mapped['session_revoked_at'],
                expires_at=mapped['session_expires_at'],
            )
            basis = SimpleNamespace(
                id=mapped['basis_id'],
                state=mapped['basis_state'],
                member_id=mapped['basis_member_id'],
                workspace_id=mapped['basis_workspace_id'],
                source_generation=mapped['basis_source_generation'],
                folder_path=mapped['basis_folder_path'],
            )
            revision = (
                SimpleNamespace(generation=mapped['revision_generation'])
                if mapped['revision_generation'] is not None else None
            )
        else:
            records = (self.db.query(models.WorkEditingSession, models.WorkBasis, models.WorkWorkspaceRevision)
                       .outerjoin(models.WorkBasis, models.WorkEditingSession.basis_id == models.WorkBasis.id)
                       .outerjoin(models.WorkWorkspaceRevision,
                                  models.WorkWorkspaceRevision.workspace_id == models.WorkBasis.workspace_id)
                       .filter(models.WorkEditingSession.id == row.id)
                       .populate_existing().first())
            refresh_ms = (time.perf_counter() - refresh_started) * 1000
            if max(target_lock_ms, refresh_ms) >= 100:
                logging.getLogger(__name__).warning(
                    'Editor identity database substage target_lock_ms=%.1f refresh_ms=%.1f',
                    target_lock_ms, refresh_ms)
            if records is None:
                raise EditorAuthenticationDenied('Editing session unavailable')
            row, basis, revision = records
            if basis is None:
                raise EditorAuthorizationDenied('Editing basis unavailable')
        now = int(self.clock())
        if (row.capture_policy != self.capture_policy or row.revoked_at is not None
                or row.expires_at <= datetime.utcfromtimestamp(now)):
            raise EditorAuthenticationDenied('Editing session unavailable')
        if row.member_id != actor.id or basis.state != 'ACTIVE' or basis.member_id != row.member_id:
            raise EditorAuthorizationDenied('Editing basis revoked')
        if (row.basis_id != basis.id or current != target or current.folder_path != basis.folder_path
                or basis.source_generation != generation or revision is None or revision.generation != generation):
            raise EditorAuthorizationDenied('Editing binding unavailable')
        return row, basis

    def open(self, actor, basis):
        target = lock_target(self.db, actor, basis.team_id, basis.project_id, basis.task_id)
        if basis.member_id != actor.id or basis.state != 'ACTIVE':raise TaskReviewError('WORK_BASIS_INACTIVE')
        from app.editor_availability import closed_editor_state
        if closed_editor_state(self.db, basis.workspace_id) is not None:
            raise EditorAuthorizationDenied('Editor unavailable')
        row = models.WorkEditingSession(id=str(uuid4()), basis_id=basis.id, member_id=actor.id,
            capture_policy=self.capture_policy,
            expires_at=datetime.utcfromtimestamp(self.clock()) + timedelta(minutes=10))
        self.db.add(row)
        self.db.flush()
        try:
            self.verify(target, row.id, basis.source_generation, prelocked_target=target)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise ProviderUnavailable('Editing session could not be verified') from None
        return {'session_id': row.id, 'expires_at': row.expires_at}


class SnapshotEditingSessions(EditingSessions):
    """方式C：管理DBで発行した編集セッションの本人・権限・失効を検証する。

    未保存バッファの不存在は検証せず、saved=Trueも作らない。発行APIは既存の
    Firebase認証と作業基準の認可を通る。session IDだけでは他の対象へ転用できない。
    """
    capture_policy = 'SAVED_SNAPSHOT_V1'

    def verify(self, target, session_id, generation, *, prelocked_target=None):
        from app.submission_authorization import SnapshotSession
        row, basis = self.identity(target, session_id, generation, prelocked_target=prelocked_target)
        return SnapshotSession(target, row.id, generation,
            int(row.expires_at.replace(tzinfo=timezone.utc).timestamp()),basis.id,basis.workspace_id)

    def verify_workspace(self, workspace_id, session_id, *, records=None, prelocked_target=None, preloaded_revision=_UNSET):
        from app.submission_authorization import SnapshotSession
        target, row, basis = (
            self.identity_for_workspace(workspace_id, session_id)
            if records is None else
            self._identity_for_workspace_records(
                workspace_id, session_id, records, prelocked_target=prelocked_target,
                preloaded_revision=preloaded_revision)
        )
        return SnapshotSession(target, row.id, basis.source_generation,
            int(row.expires_at.replace(tzinfo=timezone.utc).timestamp()),basis.id,basis.workspace_id)

    def open(self, actor, basis):
        result = super().open(actor, basis)
        return {**result, 'capture_policy': self.capture_policy}


class WorkEnvironment:
    """既存サービスへ準備・新世代取得を接続する。実rootやURLはHTTPから受けない。"""
    def __init__(self, service, sessions=None, *, editor_gateway=False, provisioner=None):
        self.service = service
        self.sessions = sessions or EditingSessions(service.db)
        self.editor_gateway = editor_gateway
        from app.workspace_provisioner import DeniedProvisioner
        self.provisioner = provisioner or DeniedProvisioner()

    def _verify_unconfigured_target_access(self, db, actor, team, project, task):
        """自動配備有効時に提出対象が未登録のタスクについて、既存と同じ所属・担当権限を検証する。"""
        from app.submission_scope import TargetForbidden, TargetInvalid
        if not isinstance(actor, models.User) or db.get(models.User, actor.id, populate_existing=True) is None:
            raise TargetForbidden('Authenticated user required')
        proj_row = db.query(models.Project).filter_by(id=project, team_id=team).first()
        task_row = db.query(models.Task).filter_by(id=task, team_id=team).first()
        if proj_row is None or task_row is None or task_row.project_id != project:
            raise TargetInvalid('Task/project/team does not match')
        if db.query(models.TeamMember).filter_by(team_id=team, user_id=actor.id).first() is None:
            raise TargetForbidden('Current team membership required')
        if task_row.assignee_id != actor.id:
            raise TargetForbidden('Submission is restricted to the registered assigned student')

    def status(self, actor, team, project, task):
        db = self.service.db
        if (getattr(self.provisioner, 'enabled', False)
                and db.get(models.TaskSubmissionTarget, task, populate_existing=True) is None):
            self._verify_unconfigured_target_access(db, actor, team, project, task)
        else:
            lock_target_readonly(db, actor, team, project, task)
        # statusは初期化・失効・セッション作成を実行しない。
        connected = isinstance(self.sessions, SnapshotEditingSessions) or not isinstance(self.sessions.authority, DeniedAuthority)
        from app.task_review import DeniedWorkspaces
        ready = not isinstance(self.service.workspaces, DeniedWorkspaces)
        active_basis = (
            self.service.db.query(models.WorkBasis)
            .filter_by(member_id=actor.id, team_id=team, project_id=project, task_id=task, state='ACTIVE')
            .order_by(models.WorkBasis.created_at.desc())
            .first()
        )
        from app.editor_availability import closed_editor_state
        availability = closed_editor_state(db, active_basis.workspace_id) if active_basis else None
        launch_enabled = ready and connected and self.editor_gateway and availability is None
        prov = self.provisioner.status_for_basis(
            self.service.db, active_basis, gateway_enabled=launch_enabled)
        return {'state': 'CONFIGURED' if ready else 'UNAVAILABLE', 'launch_enabled': launch_enabled,
                'prepare_enabled': ready,
                'session_verification_available': connected, 'editor_url': None,
                'capture_policy': self.sessions.capture_policy,
                'reason': None if ready and connected else 'EDIT_SESSION_UNVERIFIED',
                'provisioning_enabled': bool(getattr(self.provisioner, 'enabled', False)),
                'editor_availability': availability,
                **prov}

    def provision_basis(self, actor, basis, *, retry=True):
        db = self.service.db
        lock_target(db, actor, basis.team_id, basis.project_id, basis.task_id)
        if basis.member_id != actor.id or basis.state != 'ACTIVE':
            raise TaskReviewError('WORK_BASIS_INACTIVE')
        from app.editor_availability import closed_editor_state
        if closed_editor_state(db, basis.workspace_id) is not None:
            raise EditorAuthorizationDenied('Editor unavailable')
        if not getattr(self.provisioner, 'enabled', False):
            raise ProviderUnavailable('Workspace provisioner is not connected')
        prov = self.provisioner.provision(db, actor, basis, retry=retry)
        return {'basis_id': basis.id, 'workspace_id': basis.workspace_id, **prov}

    def _integrated_expected_files(self, actor, old):
        """統合済み提出内容と作業領域の一致判定用に、サーバー管理Gitから期待マニフェストを構築する。"""
        db = self.service.db
        if old is None or old.member_id != actor.id:
            return None
        pending = (
            db.query(models.TaskSubmission.id)
            .join(models.WorkCaptureBinding, models.WorkCaptureBinding.submission_id == models.TaskSubmission.id)
            .filter(
                models.WorkCaptureBinding.basis_id == old.id,
                models.TaskSubmission.state == 'PROCESSING',
            )
            .first()
        )
        if pending is not None:
            return None
        sub = (
            db.query(models.TaskSubmission)
            .join(models.WorkCaptureBinding, models.WorkCaptureBinding.submission_id == models.TaskSubmission.id)
            .join(models.TaskReviewConversion, models.TaskReviewConversion.submission_id == models.TaskSubmission.id)
            .join(models.ChangeRequest, models.ChangeRequest.id == models.TaskReviewConversion.change_request_id)
            .join(models.ChangeRequestIntegration, models.ChangeRequestIntegration.change_request_id == models.ChangeRequest.id)
            .filter(
                models.WorkCaptureBinding.basis_id == old.id,
                models.WorkCaptureBinding.workspace_id == old.workspace_id,
                models.WorkCaptureBinding.source_generation == old.source_generation,
                models.TaskSubmission.student_id == actor.id,
                models.TaskSubmission.team_id == old.team_id,
                models.TaskSubmission.project_id == old.project_id,
                models.TaskSubmission.task_id == old.task_id,
                models.TaskSubmission.folder_path == old.folder_path,
                models.TaskSubmission.state == 'SUBMITTED',
                models.TaskReviewConversion.state == 'READY',
                models.ChangeRequest.project_id == old.project_id,
                models.ChangeRequest.submitted_by == actor.id,
                models.ChangeRequestIntegration.status == 'COMPLETED',
            )
            .order_by(models.TaskSubmission.submitted_at.desc(), models.TaskSubmission.created_at.desc())
            .first()
        )
        if sub is None or not sub.commit_id:
            return None
        newer = (
            db.query(models.TaskSubmission.id)
            .join(models.WorkCaptureBinding, models.WorkCaptureBinding.submission_id == models.TaskSubmission.id)
            .filter(
                models.WorkCaptureBinding.basis_id == old.id,
                models.TaskSubmission.created_at > sub.created_at,
            )
            .first()
        )
        if newer is not None:
            return None
        try:
            with self.service.session_factory(old.project_id) as git:
                if git.basis_ref(old.id) != old.base_commit:
                    return None
                if git.read_ref(('task-submissions', sub.id)) != sub.commit_id:
                    return None
                base_entries = git.entries(old.base_commit)
                sub_entries = git.entries(sub.commit_id)
                prefix = old.folder_path + '/'
                if all(p.startswith(prefix) for p in sub_entries):
                    prefixed_sub = sub_entries
                else:
                    if any(not p or p.startswith('/') or '..' in p.split('/') for p in sub_entries):
                        return None
                    prefixed_sub = {prefix + p: v for p, v in sub_entries.items()}
                merged = {p: v for p, v in base_entries.items() if not p.startswith(prefix)}
                merged.update(prefixed_sub)
                if len(merged) > 1000:
                    return None
                expected = {}
                total_bytes = 0
                for path, (mode, oid) in merged.items():
                    if mode not in ('100644', '100755'):
                        return None
                    body = git.blob(oid)
                    if len(body) > 1024 * 1024:
                        return None
                    total_bytes += len(body)
                    if total_bytes > 10 * 1024 * 1024:
                        return None
                    expected[path] = [mode, hashlib.sha256(body).hexdigest()]
                return expected
        except Exception:
            return None

    def prepare(self, actor, team, project, task, request_id, previous=None, session_id=None):
        db = self.service.db
        if (getattr(self.provisioner, 'enabled', False)
                and db.get(models.TaskSubmissionTarget, task, populate_existing=True) is None):
            from app.submission_targets import register_system_submission_target
            try:
                register_system_submission_target(
                    db,
                    actor=actor,
                    team_id=team,
                    project_id=project,
                    task_id=task,
                    student_id=actor.id,
                )
            except Exception:
                db.rollback()
                raise
        lock_target(db, actor, team, project, task)
        existing = db.query(models.WorkEnvironmentOperation).filter_by(member_id=actor.id, request_id=request_id).first()
        if existing:
            if existing.handoff_record is not None:
                raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
            if (existing.team_id, existing.project_id, existing.task_id, existing.previous_basis_id, existing.editing_session_id) != (team, project, task, previous, session_id):
                raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
            result = self.operation_public(existing)
            if getattr(self.provisioner, 'enabled', False) and existing.state == 'CONFIRMED' and existing.result_basis_id:
                existing_basis = db.get(models.WorkBasis, existing.result_basis_id, populate_existing=True)
                from app.editor_availability import closed_editor_state
                available = existing_basis and closed_editor_state(db, existing_basis.workspace_id) is None
                result.update(self.provisioner.status_for_basis(
                    db, existing_basis, gateway_enabled=self.editor_gateway and bool(available)))
            return result
        if not self.status(actor, team, project, task)['prepare_enabled']:
            raise ProviderUnavailable('Environment is not connected')
        if bool(previous) != bool(session_id):raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
        if db.query(models.WorkEnvironmentOperation).filter_by(member_id=actor.id,
                project_id=project, task_id=task).filter(
                    models.WorkEnvironmentOperation.state.in_(('PRE_RPC', 'PROCESSING'))).first():
            raise TaskReviewError('ENVIRONMENT_OUTCOME_UNKNOWN')
        if previous is None and db.query(models.WorkBasis).filter_by(member_id=actor.id,
                project_id=project, task_id=task, state='ACTIVE').first():
            raise TaskReviewError('WORK_BASIS_INACTIVE')
        old = None
        if previous:
            old = db.get(models.WorkBasis, previous, populate_existing=True)
            if old is None or (old.member_id, old.team_id, old.project_id, old.task_id) != (actor.id, team, project, task):
                raise TaskReviewError('WORK_BASIS_NOT_FOUND')
            target = lock_target(db, actor, team, project, task)
            session = db.get(models.WorkEditingSession, session_id, populate_existing=True)
            if session is None or session.basis_id != old.id:
                raise TaskReviewError('EDIT_SESSION_UNVERIFIED')
            saved = self.sessions.verify(target, session_id, old.source_generation)
            # 保存済み未提出変更も、管理側の全体比較が一致しない限り更新を拒否する。
            # 最新版取得は方式Cでも別問題。未保存変更を保護できない間は拒否する。
            if isinstance(saved, VerifiedSession) and saved.saved is not True:raise TaskReviewError('UNSAVED_CHANGES')
            check = getattr(self.service.workspaces, 'unchanged', None)
            if check is None:
                raise TaskReviewError('UNSUBMITTED_CHANGES')
            if check(old) is not True:
                expected_files = self._integrated_expected_files(actor, old)
                if expected_files is None:
                    raise TaskReviewError('UNSUBMITTED_CHANGES')
                try:
                    matched = check(old, expected_files=expected_files)
                except TypeError:
                    matched = False
                if matched is not True:
                    raise TaskReviewError('UNSUBMITTED_CHANGES')
        if previous is None:
            storage = getattr(self.service, 'storage', None)
            if storage is not None and hasattr(storage, 'initialize'):
                if storage.status(project, actor.id).get('repository_state') != 'ready':
                    storage.initialize(project)
                with self.service.session_factory(project) as git:
                    if git.read_ref(('heads', 'main')) is None:
                        target = lock_target(db, actor, team, project, task)
                        tree = git.tree({f'{target.folder_path}/README.md': ('100644', f'# Task {task}\n'.encode('utf-8'))})
                        commit = git.run('commit-tree', tree, data=b'Initial repository setup\n').decode().strip()
                        with git.git_lock(git.shared, 'packed-refs.lock'), git.new_directory(git.shared, 'refs') as refs:
                            with git.new_directory(refs, 'heads') as heads:
                                if git.read_ref(('heads', 'main')) is None:
                                    git.write_once(heads, 'main', (commit + '\n').encode())
        operation = models.WorkEnvironmentOperation(id=str(uuid4()), request_id=request_id,
            member_id=actor.id, team_id=team, project_id=project, task_id=task,
            previous_basis_id=previous, editing_session_id=session_id,
            state='PRE_RPC' if previous is None else 'PROCESSING')
        from app.workspace_provisioner import WorkspaceProvisioner
        managed = isinstance(self.provisioner, WorkspaceProvisioner)
        with self.provisioner._capacity_reservation_lock(db) if managed else nullcontext():
            if managed:
                self.provisioner.check_retained_capacity(db)
            db.add(operation)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT') from None
        return self._complete_preparation(actor, operation, old)

    def resume_initial_preparation(self, actor, team, project, task, request_id):
        db = self.service.db
        lock_target(db, actor, team, project, task)
        operation = db.query(models.WorkEnvironmentOperation).filter_by(
            member_id=actor.id, team_id=team, project_id=project, task_id=task,
            request_id=request_id, previous_basis_id=None, editing_session_id=None,
        ).with_for_update().first()
        if operation is None:
            raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
        if operation.state == 'CONFIRMED':
            return self.operation_public(operation)
        # 旧台帳の空欄は送信前の証拠にしない。
        if operation.state != 'PRE_RPC' or operation.result_basis_id is not None or operation.base_commit is not None:
            raise TaskReviewError('ENVIRONMENT_OUTCOME_UNKNOWN')
        if (db.query(models.WorkBasis).filter_by(task_id=task).first()
                or db.query(models.WorkWorkspaceProvisioning).filter_by(task_id=task).first()
                or not self.status(actor, team, project, task)['prepare_enabled']):
            raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
        # 通常準備と同じ Git → DB の順で取り直す。送信権は後段の条件付き更新で取得する。
        db.commit()
        return self._complete_preparation(actor, operation, None, restoring=True)

    def _complete_preparation(self, actor, operation, old, *, restoring=False):
        db = self.service.db
        operation_id, request_id, state = operation.id, operation.request_id, operation.state
        team, project, task = operation.team_id, operation.project_id, operation.task_id
        if restoring:
            state = 'PRE_RPC'
        try:
            def bind_initialization(basis_id,base):
                # RPC前にrequest・基準・basis IDを永続結合する。応答を失っても
                # 読取り照会で同じ受付を特定でき、別の初期化を推測で開始しない。
                if restoring and (db.query(models.WorkBasis).filter_by(task_id=task).first()
                                  or db.query(models.WorkWorkspaceProvisioning).filter_by(task_id=task).first()):
                    raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
                changed=db.query(models.WorkEnvironmentOperation).filter_by(id=operation_id,
                    state=state,result_basis_id=None,base_commit=None).update(
                        {'state':'PROCESSING','result_basis_id':basis_id,'base_commit':base},
                        synchronize_session=False)
                if changed!=1:raise ProviderUnavailable('Initialization admission changed')
                db.commit()
            basis = self.service.start(actor, team, project, task,
                initialization_request_id=request_id,before_initialize=bind_initialization)
            # 方式Cは旧ウィンドウの未保存状態を保証しない。新世代へ切り替えても
            # 旧環境・旧基準・セッションを保持し、開いたままの作業を失効させない。
            if old is not None and not isinstance(self.sessions,SnapshotEditingSessions):
                self.service.end(actor, old.id, 'SUPERSEDED')
            operation = db.get(models.WorkEnvironmentOperation, operation_id, populate_existing=True)
            operation.result_basis_id = basis.id
            operation.state = 'CONFIRMED'
            db.commit()
        except Exception:
            # 初期化が実行された可能性を隠さない。新ID発行・自動再実行はしない。
            db.rollback()
            raise ProviderUnavailable('Environment preparation outcome unknown') from None
        return self.finish_preparation(actor, operation, basis)

    def finish_preparation(self, actor, operation, basis):
        db = self.service.db
        result = self.operation_public(operation)
        if getattr(self.provisioner, 'enabled', False):
            try:
                prov = self.provisioner.provision(db, actor, basis)
            except TaskReviewError as exc:
                prov = {
                    'provisioning_state': 'FAILED',
                    'auto_connect_ready': False,
                    'editor_path': None,
                    'provisioning_reason': exc.code,
                }
            result.update(prov)
        return result

    @staticmethod
    def operation_public(row):
        return {'request_id': row.request_id, 'state': row.state, 'basis_id': row.result_basis_id,
                'outcome': 'RECORDED', 'previous_basis_id': row.previous_basis_id}

    def inspect_operation(self,actor,row):
        target=lock_target(self.service.db,actor,row.team_id,row.project_id,row.task_id)
        if row.member_id!=actor.id:raise ProviderUnavailable('Environment lookup denied')
        result=self.operation_public(row)
        if row.state == 'FAILED' and row.handoff_record and row.result_basis_id is None:
            return result
        if row.state in ('PRE_RPC', 'PROCESSING'):
            # 未結合は管理DB側の段階を示す。初期化の未実行や再送の許可を意味しない。
            if row.result_basis_id and row.base_commit:
                result['initialization_binding'] = 'BOUND'
            elif row.result_basis_id is None and row.base_commit is None:
                result['initialization_binding'] = 'UNBOUND'
            else:
                result['initialization_binding'] = 'INCONSISTENT'
        inspect=getattr(self.service.workspaces,'lookup_operation',None)
        if inspect is not None and row.result_basis_id and row.base_commit:
            # 読取り照会だけを行う。証拠がCOMPLETEでもDB確認済みへ自動遷移しない。
            evidence=inspect(row,target)
            result['initialization_state']=evidence.get('state','UNKNOWN')
        else:result['initialization_state']='UNKNOWN'
        return result
