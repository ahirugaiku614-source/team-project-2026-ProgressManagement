"""Finalize only empty teams, using durable targets and verified external receipts."""
from dataclasses import replace
from datetime import datetime
from uuid import uuid4

from sqlalchemy import select

from app import models as m
from app.editor_password_store import deployment_version
from app.project_storage import get_project_storage
from app.provisioner_rpc import PersonalCredential
from app.provisioning_jobs import execution_lock


class CleanupPending(Exception):
    """A recorded operation or resource cannot yet be reconciled."""


def _inventory(db, team):
    projects = set(db.scalars(select(m.Project.id).filter_by(team_id=team)))
    bases = db.query(m.WorkBasis).filter_by(team_id=team).all()
    rows = {r.workspace_id: r for r in db.query(m.WorkWorkspaceProvisioning).filter_by(team_id=team)}
    operations = db.query(m.WorkEnvironmentOperation).filter_by(team_id=team).all()
    # 初期化前に終了した引継ぎには削除対象の作業基準がない。
    operations = [o for o in operations if not (
        o.state == 'FAILED' and o.handoff_record and o.previous_basis_id and o.result_basis_id is None)]
    if (any(o.state != 'CONFIRMED' for o in operations)
            or db.query(m.TaskSubmission).filter_by(team_id=team, state='PROCESSING').first()
            or db.query(m.ChangeRequestIntegration).filter(
                m.ChangeRequestIntegration.project_id.in_(projects),
                m.ChangeRequestIntegration.status == 'PREPARED').first()
            or db.query(m.TaskReviewConversion).join(m.WorkBasis).filter(
                m.WorkBasis.team_id == team, m.TaskReviewConversion.state == 'PREPARED').first()):
        raise CleanupPending()
    if {b.workspace_id for b in bases} != set(rows):
        raise CleanupPending()
    if {o.result_basis_id for o in operations} != {b.id for b in bases}:
        raise CleanupPending()
    inventory = {('project', str(p)): {'project_id': p} for p in projects}
    for basis in bases:
        row = rows[basis.workspace_id]
        revision = db.get(m.WorkWorkspaceRevision, basis.workspace_id)
        if revision is None or revision.generation != basis.source_generation:
            raise CleanupPending()
        fields = ('workspace_id', 'project_id', 'team_id', 'task_id', 'member_id', 'source_generation')
        matches = [o for o in operations if o.result_basis_id == basis.id]
        if (row.state not in ('READY', 'RETIRED') or len(matches) != 1 or basis.project_id not in projects
                or row.basis_id != basis.id or any(getattr(row, k) != getattr(basis, k) for k in fields)
                or any(getattr(matches[0], k) != getattr(basis, k)
                       for k in ('project_id', 'team_id', 'task_id', 'member_id'))):
            raise CleanupPending()
        binding = {k: getattr(row, k) for k in fields}
        binding.update(basis_id=basis.id, request_id=matches[0].request_id)
        pending = db.query(m.WorkEditorAvailability).filter(
            m.WorkEditorAvailability.workspace_id == row.workspace_id,
            m.WorkEditorAvailability.state != 'RESUMED').limit(2).all()
        if pending:
            op = pending[0]
            if (len(pending) != 1 or op.state != 'SUSPENDED' or row.state != 'READY'
                    or row.failure_code is not None or row.reservation_held == op.release_on_suspend
                    or (op.basis_id, op.generation, op.request_id) !=
                       (basis.id, basis.source_generation, binding['request_id'])):
                raise CleanupPending()
            binding['suspension'] = dict(operation_id=op.operation_id, container_id=op.container_id, files=op.files)
        elif not row.reservation_held:
            raise CleanupPending()
        slot = db.query(m.EditorPasswordSlot).filter_by(workspace_id=row.workspace_id).one_or_none()
        if slot:
            if ((slot.user_id, slot.generation, slot.request_id) !=
                    (row.member_id, row.source_generation, matches[0].request_id)
                    or db.query(m.EditorPasswordRollout).filter_by(slot_id=slot.id, state='RESERVED').first()):
                raise CleanupPending()
            binding['version'] = deployment_version(db, slot)
        inventory['workspace', row.workspace_id] = binding
    return inventory


def cleanup_readiness_basis(db, row, operation_id, request_id):
    """Authorize only the collector readiness probe for this recorded deletion."""
    asset = db.get(m.TeamCleanupAsset, operation_id)
    if (asset is None or asset.kind != 'workspace' or asset.target != row.workspace_id
            or asset.state not in ('NEW', 'PREPARED', 'DISPATCHED') or row.state != 'READY'):
        raise CleanupPending()
    leave = db.get(m.TeamLeaveOperation, asset.operation_id)
    team = db.get(m.Team, row.team_id)
    if (leave is None or not leave.confirm_delete or not leave.deletion_pending
            or leave.team_id != row.team_id or team is None or not team.deleting
            or db.query(m.TeamMember).filter_by(team_id=row.team_id).first()):
        raise CleanupPending()
    inventory = _inventory(db, team.id)
    if (asset.binding.get('request_id') != request_id
            or inventory.get(('workspace', row.workspace_id)) != asset.binding):
        raise CleanupPending()
    return db.get(m.WorkBasis, row.basis_id)


def _workspace_step(db, asset, provisioner):
    if provisioner is None or not callable(getattr(provisioner.driver, 'team_cleanup', None)):
        raise CleanupPending()
    b = asset.binding
    spec = provisioner._build_spec(db.get(m.WorkBasis, b['basis_id']))
    if 'version' in b:
        spec = replace(spec, credential=PersonalCredential(b['request_id'], b['version']))

    def rpc(action):
        options = {'suspension': b['suspension']} if 'suspension' in b else {}
        return provisioner.driver.team_cleanup(spec, b['request_id'], asset.id, action, pins=asset.pins, **options)

    if asset.state == 'NEW':
        reply = rpc('INSPECT')
        if reply['state'] != 'PREPARED':
            raise CleanupPending()
        asset.pins = reply['pins']
        asset.state = 'PREPARED'
    elif asset.state in ('PREPARED', 'DISPATCHED'):
        if asset.state == 'DISPATCHED':
            state = rpc('STATUS')['state']
            if state == 'COMPLETE':
                asset.state = 'DONE'
                return
            if state not in ('PREPARED', 'IN_PROGRESS'):
                raise CleanupPending()
        asset.state = 'DISPATCHED'
        db.commit()  # A lost response now leads to signed STATUS on the same id.
        if rpc('APPLY')['state'] != 'COMPLETE':
            raise CleanupPending()
        asset.state = 'DONE'
    else:
        raise CleanupPending()


def _finalize(db, team, op):
    projects = select(m.Project.id).filter_by(team_id=team)
    changes = select(m.ChangeRequest.id).where(m.ChangeRequest.project_id.in_(projects))
    submissions = select(m.TaskSubmission.id).filter_by(team_id=team)
    bases = select(m.WorkBasis.id).filter_by(team_id=team)
    workspaces = select(m.WorkBasis.workspace_id).filter_by(team_id=team)
    slots = select(m.EditorPasswordSlot.id).where(m.EditorPasswordSlot.workspace_id.in_(workspaces))
    sessions = select(m.WorkEditingSession.id).where(m.WorkEditingSession.basis_id.in_(bases))
    conversations = select(m.DirectConversation.id).filter_by(team_id=team)
    tasks = select(m.Task.id).filter_by(team_id=team)
    for table, predicate in (
        (m.WorkEditorAccess, m.WorkEditorAccess.session_id.in_(sessions)),
        (m.WorkEditingSession, m.WorkEditingSession.basis_id.in_(bases)),
        (m.TaskReviewConversion, m.TaskReviewConversion.submission_id.in_(submissions)),
        (m.TaskDeletionIntent, m.TaskDeletionIntent.submission_id.in_(submissions)),
        (m.WorkReviewPreview, m.WorkReviewPreview.submission_id.in_(submissions)),
        (m.WorkCaptureBinding, m.WorkCaptureBinding.submission_id.in_(submissions)),
        (m.WorkCollectionDiagnostic, m.WorkCollectionDiagnostic.submission_id.in_(submissions)),
        (m.TaskSubmission, m.TaskSubmission.team_id == team),
        (m.SubmissionPermit, m.SubmissionPermit.team_id == team),
        (m.EditorPasswordRollout, m.EditorPasswordRollout.slot_id.in_(slots)),
        (m.EditorPasswordSlot, m.EditorPasswordSlot.workspace_id.in_(workspaces)),
        (m.WorkWorkspaceProvisioning, m.WorkWorkspaceProvisioning.team_id == team),
        (m.WorkWorkspaceRevision, m.WorkWorkspaceRevision.workspace_id.in_(workspaces)),
        (m.WorkEnvironmentOperation, m.WorkEnvironmentOperation.team_id == team),
        (m.WorkBasis, m.WorkBasis.team_id == team),
        (m.ChangeRequestIntegration, m.ChangeRequestIntegration.change_request_id.in_(changes)),
        (m.ChangeRequestReview, m.ChangeRequestReview.change_request_id.in_(changes)),
        (m.ChangeRequest, m.ChangeRequest.project_id.in_(projects)),
        (m.TaskSubmissionTarget, m.TaskSubmissionTarget.task_id.in_(tasks)),
        (m.Task, m.Task.team_id == team),
        (m.ChatMessage, m.ChatMessage.project_id.in_(projects)),
        (m.DirectMessage, m.DirectMessage.conversation_id.in_(conversations)),
        (m.DirectConversation, m.DirectConversation.team_id == team),
        (m.Project, m.Project.team_id == team),
        (m.Team, (m.Team.id == team) & m.Team.deleting.is_(True)),
        (m.TeamCleanupAsset, m.TeamCleanupAsset.operation_id == op.operation_id),
    ):
        db.query(table).filter(predicate).delete(synchronize_session=False)
    op.deletion_pending = False


def process_cleanup(db, provisioner=None, storage=None):
    # Share the runtime lock with provisioning and password rollout across workers.
    with execution_lock(db) as acquired:
        if not acquired:
            return False
        op = db.query(m.TeamLeaveOperation).filter_by(deletion_pending=True).order_by(
            m.TeamLeaveOperation.checked_at.asc().nulls_first(), m.TeamLeaveOperation.operation_id).first()
        if not op:
            return False
        op.checked_at = datetime.utcnow()
        db.commit()  # rotate even when this team has an unresolved receipt
        team = db.query(m.Team).filter_by(id=op.team_id, deleting=True).with_for_update().one_or_none()
        if not op.confirm_delete or not team or db.query(m.TeamMember).filter_by(team_id=team.id).first():
            return False
        try:
            inventory = _inventory(db, team.id)
            assets = db.query(m.TeamCleanupAsset).filter_by(operation_id=op.operation_id).all()
            if not assets and inventory:
                db.add_all(m.TeamCleanupAsset(id=str(uuid4()), operation_id=op.operation_id,
                           kind=k, target=t, binding=b, state='NEW') for (k,t),b in inventory.items())
            else:
                if {(a.kind,a.target): a.binding for a in assets} != inventory:
                    raise CleanupPending()
                # Keep the Git authority and DB evidence until workspace removal is proven.
                asset = next((a for a in sorted(assets, key=lambda a: a.kind == 'project')
                              if a.state != 'DONE'), None)
                if asset is None:
                    _finalize(db, team.id, op)
                elif asset.kind == 'workspace':
                    _workspace_step(db, asset, provisioner)
                else:
                    from app.task_review import TaskReviewService
                    project = storage or get_project_storage()
                    project_id = asset.binding['project_id']
                    bases = db.query(m.WorkBasis).filter_by(team_id=team.id, project_id=project_id)
                    basis_records = {f'{basis.id}.basis': TaskReviewService._basis_record(basis) for basis in bases}
                    pins = project.cleanup_project(project_id, asset.id, asset.pins, basis_records=basis_records)
                    if asset.pins is None:
                        asset.pins, asset.state = pins, 'PREPARED'
                    else:
                        asset.state = 'DONE'
            db.commit()
            return True
        except CleanupPending:
            db.rollback()
            return False
