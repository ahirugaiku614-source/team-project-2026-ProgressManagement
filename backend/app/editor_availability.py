"""署名付きの停止確定と再開予約を配備台帳と同時に記録する。"""

import argparse
from dataclasses import replace
from datetime import datetime
import json
import re
from uuid import UUID

from app import models as m
from app.editor_password_store import deployment_version
from app.provisioner_rpc import PersonalCredential
from app.provisioning_jobs import _authorized, execution_lock
from app.submissions import lock_target
from app.team_leave import lock_team
from app.workspace_provisioner import ProvisioningPolicy, WorkspaceProvisioner


class AvailabilityBlocked(Exception):
    pass


def check(condition):
    if not condition:
        raise AvailabilityBlocked("Editor availability verification failed")


def closed_editor_state(db, workspace_id):
    states = db.query(m.WorkEditorAvailability.state).filter(
        m.WorkEditorAvailability.workspace_id == workspace_id,
        m.WorkEditorAvailability.state != 'RESUMED',
    ).limit(2).all()
    check(len(states) <= 1)
    return states[0][0] if states else None


def target(db, args):
    row = db.get(m.WorkWorkspaceProvisioning, args.workspace, populate_existing=True)
    check(row is not None)
    team = lock_team(db, m.Team.id == row.team_id, shared=True)
    check(team is not None and not team.deleting)
    actor = db.get(m.User, row.member_id)
    lock_target(db, actor, row.team_id, row.project_id, row.task_id)
    row = db.query(m.WorkWorkspaceProvisioning).filter_by(workspace_id=args.workspace).populate_existing().with_for_update().one_or_none()
    check(row is not None and (row.state, row.failure_code, row.basis_id, row.source_generation)
          == ('READY', None, args.basis, args.generation))
    basis = _authorized(db, row)
    check(db.query(m.WorkEnvironmentOperation.id).filter_by(
        request_id=args.request, member_id=row.member_id, team_id=row.team_id,
        project_id=row.project_id, task_id=row.task_id, result_basis_id=basis.id, state='CONFIRMED',
    ).one_or_none() is not None)
    check(db.query(m.WorkEnvironmentOperation.id).filter_by(
        member_id=row.member_id, team_id=row.team_id, project_id=row.project_id, task_id=row.task_id,
    ).filter(~m.WorkEnvironmentOperation.state.in_(('CONFIRMED', 'FAILED'))).first() is None)
    check(db.query(m.TaskSubmission.id).join(m.WorkCaptureBinding,
        m.TaskSubmission.id == m.WorkCaptureBinding.submission_id).filter(
            m.WorkCaptureBinding.basis_id == basis.id, m.TaskSubmission.state == 'PROCESSING',
        ).first() is None)
    check(db.query(m.ChangeRequestIntegration.change_request_id).filter_by(
        project_id=row.project_id, status='PREPARED',
    ).first() is None)
    return row, basis


def operation(db, args):
    op = db.get(m.WorkEditorAvailability, args.operation_id, populate_existing=True)
    if op is not None:
        check((op.workspace_id, op.basis_id, op.generation, op.request_id, op.container_id, op.files)
              == (args.workspace, args.basis, args.generation, args.request, args.container_id, args.files))
    return op


def operation_spec(db, driver, args, row, basis, action):
    spec = WorkspaceProvisioner(driver)._build_spec(basis)
    slot = db.query(m.EditorPasswordSlot).filter_by(
        workspace_id=args.workspace, generation=args.generation,
    ).one_or_none()
    if slot is None:
        return spec
    check(slot.user_id == row.member_id and slot.request_id == args.request)
    if action == 'suspend':
        check(slot.state == 'APPLIED')
        check(db.query(m.EditorPasswordRollout.operation_id).filter_by(
            slot_id=slot.id, state='RESERVED',
        ).first() is None)
    return replace(spec, credential=PersonalCredential(args.request, deployment_version(db, slot)))


def reserve_resume(db, provisioner, args):
    with provisioner._capacity_reservation_lock(db):
        row, basis = target(db, args)
        op = operation(db, args)
        check(op is not None and op.state == 'SUSPENDED')
        check(row.reservation_held == (not op.release_on_suspend))
        if not row.reservation_held and not provisioner.has_editor_capacity(db, row.member_id):
            db.rollback()
            return None
        spec = operation_spec(db, provisioner.driver, args, row, basis, 'resume')
        row.reservation_held = True
        op.state = 'RESUMING'
        db.commit()
        return spec


def run(db, driver, action, args, *, policy=None):
    check(action in ('suspend', 'resume', 'status'))
    check(all(re.fullmatch('[0-9a-f]{64}', field) for field in (args.container_id, args.files)))
    check(args.generation > 0)
    with execution_lock(db) as acquired:
        check(acquired)
        row, basis = target(db, args)
        op = operation(db, args)
        rpc_action = 'status'
        if op is None:
            if action == 'status':
                return {'operation_id': args.operation_id, 'state': 'MISSING'}
            check(action == 'suspend' and args.quiescent and closed_editor_state(db, args.workspace) is None)
            check(row.reservation_held)
            # Reject a preparing password change before closing the gate or revoking sessions.
            operation_spec(db, driver, args, row, basis, 'suspend')
            op = m.WorkEditorAvailability(operation_id=args.operation_id, workspace_id=args.workspace,
                basis_id=args.basis, generation=args.generation, request_id=args.request,
                container_id=args.container_id, files=args.files, state='SUSPENDING', release_on_suspend=True)
            db.add(op)
            db.query(m.WorkEditingSession).filter_by(basis_id=basis.id, revoked_at=None).update(
                {'revoked_at': datetime.utcnow()}, synchronize_session=False)
            rpc_action = 'suspend'
        elif op.state == 'SUSPENDED' and action == 'resume':
            check(args.quiescent)
            check(row.reservation_held or policy is not None)
            spec = reserve_resume(db, WorkspaceProvisioner(driver, policy=policy), args)
            if spec is None:
                return {'operation_id': args.operation_id, 'state': 'SUSPENDED',
                        'reason': 'PROVISIONING_CAPACITY_EXCEEDED'}
            rpc_action = 'resume'
        elif op.state in ('SUSPENDED', 'RESUMED'):
            return {'operation_id': args.operation_id, 'state': op.state}
        # Resume validates its entire request before committing the reservation.
        # After that boundary even a missing reply must retain the slot.
        if rpc_action != 'resume':
            db.commit()
            row, basis = target(db, args)
            op = operation(db, args)
            check(row.reservation_held and op is not None and op.state in ('SUSPENDING', 'RESUMING'))
            spec = operation_spec(db, driver, args, row, basis, 'status')
            db.commit()
        reply = driver.editor_availability(spec, args.request, args.operation_id, rpc_action,
                                           container_id=args.container_id, files=args.files)
        row, _ = target(db, args)
        op = operation(db, args)
        check(op is not None and op.state in ('SUSPENDING', 'RESUMING'))
        if (op.state == 'SUSPENDING' and action == 'suspend' and rpc_action == 'status'
                and reply == 'DRAINING'):
            check(args.quiescent)
            row, basis = target(db, args)
            spec = operation_spec(db, driver, args, row, basis, 'suspend')
            db.commit()
            reply = driver.editor_availability(spec, args.request, args.operation_id, 'suspend',
                                               container_id=args.container_id, files=args.files)
            row, _ = target(db, args)
            op = operation(db, args)
            check(op is not None and op.state == 'SUSPENDING')
        if op.state == 'SUSPENDING' and reply == 'SUSPENDED':
            check(row.reservation_held)
            if op.release_on_suspend:
                row.reservation_held = False
            op.state = 'SUSPENDED'
        elif op.state == 'RESUMING' and reply == 'RESUMED':
            op.state = 'RESUMED'
        result = {'operation_id': op.operation_id, 'state': op.state}
        if op.state in ('SUSPENDING', 'RESUMING'):
            result['runtime_state'] = reply
        db.commit()
        return result


def main():
    from app.db.database import SessionLocal
    from app.provisioner_runtime import build_remote_provisioner_driver
    from app.workspace_bootstrap import private_bytes

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('suspend', 'resume', 'status'))
    parser.add_argument('--settings', required=True)
    for flag in ('workspace', 'basis', 'request', 'operation-id'):
        parser.add_argument(f'--{flag}', required=True, type=lambda value: str(UUID(value)))
    parser.add_argument('--generation', required=True, type=int)
    parser.add_argument('--container-id', required=True)
    parser.add_argument('--files', required=True)
    parser.add_argument('--quiescent', action='store_true',
                        help='Confirm there are no unsaved edits, connections or active operations')
    args = parser.parse_args()
    try:
        settings = json.loads(private_bytes(args.settings, 65536))
        driver = build_remote_provisioner_driver(settings['provisioner'], enabled=True)
        with SessionLocal() as db:
            config = settings['provisioner']
            policy = None
            if 'max_total' in config and 'max_per_member' in config:
                policy = ProvisioningPolicy(max_total=int(config['max_total']),
                                            max_per_member=int(config['max_per_member']))
            print(json.dumps(run(db, driver, args.action, args, policy=policy)))
        return 0
    except Exception:
        print('Editor availability unconfirmed; use status with the original operation ID')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
