"""チーム単位の所属変更。外部資産の操作はこのトランザクションで行わない。"""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import false, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models
from app.authentication import verify_firebase_token
from app.db.database import get_db


router = APIRouter(prefix="/api/teams")


class LeaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    confirm_delete: StrictBool
    successor_id: int | None = Field(default=None, gt=0, strict=True)


def lock_team(db, condition, *, shared=False):
    # PostgreSQLでは参加・脱退ともに同じ永続行を先にロックする。
    if not shared and db.get_bind().dialect.name == "sqlite":
        db.execute(update(models.Team).where(false()).values(name=models.Team.name))
    return db.scalar(select(models.Team).where(condition).with_for_update(read=shared)
                     .execution_options(populate_existing=True))


def current_actor(claims, db):
    uid = claims.get("uid")
    if not isinstance(uid, str) or not uid:
        raise HTTPException(401, "Authenticated user required")
    actor = db.scalar(select(models.User).where(models.User.firebase_uid == uid))
    if actor is None:
        raise HTTPException(404, "User not found")
    return actor


def members_for_leave(db, team, actor, *, lock=False):
    if team is None or team.deleting:
        raise HTTPException(404, "Team not found")
    stmt = select(models.TeamMember).where(models.TeamMember.team_id == team.id).order_by(models.TeamMember.user_id)
    if lock:
        stmt = stmt.with_for_update()
    members = {m.user_id: m for m in db.scalars(stmt.execution_options(populate_existing=True))}
    member = members.pop(actor.id, None)
    if member is None:
        raise HTTPException(403, "Team membership required")
    return member, members


@router.get("/{team_id}/leave-preview")
def preview(team_id: int, claims=Depends(verify_firebase_token), db: Session = Depends(get_db)):
    actor = current_actor(claims, db)
    team = lock_team(db, models.Team.id == team_id, shared=True)
    member, remaining = members_for_leave(db, team, actor)
    owner = member.role == "owner"
    successors = []
    if owner and remaining:
        users = db.scalars(select(models.User).where(models.User.id.in_(remaining)).order_by(models.User.id))
        successors = [{"user_id": user.id, "name": user.name or user.email} for user in users]
    return {"team_id": team.id, "team_name": team.name, "is_owner": owner,
            "is_last": not remaining, "successors": successors}


def revoke_team_access(db, team_id, user_id):
    db.query(models.Task).filter_by(team_id=team_id, assignee_id=user_id).update(
        {"assignee_id": None}, synchronize_session=False)
    basis_ids = select(models.WorkBasis.id).where(
        models.WorkBasis.team_id == team_id, models.WorkBasis.member_id == user_id)
    sessions = db.query(models.WorkEditingSession).filter(
        models.WorkEditingSession.basis_id.in_(basis_ids), models.WorkEditingSession.member_id == user_id)
    session_ids = sessions.with_entities(models.WorkEditingSession.id).statement
    db.query(models.WorkEditorAccess).filter(models.WorkEditorAccess.session_id.in_(session_ids)).delete(
        synchronize_session=False)
    sessions.filter(models.WorkEditingSession.revoked_at.is_(None)).update(
        {"revoked_at": datetime.utcnow()}, synchronize_session=False)
    db.query(models.WorkBasis).filter_by(team_id=team_id, member_id=user_id, state="ACTIVE").update(
        {"state": "REVOKED"}, synchronize_session=False)


def operation_result(op, user_id, team_id, request):
    if (op.user_id, op.team_id, op.confirm_delete, op.successor_id) != (
            user_id, team_id, request.confirm_delete, request.successor_id):
        raise HTTPException(409, "Leave operation ID already used")
    # The response records whether this leave requested deletion. The worker
    # independently advances deletion_pending when physical cleanup finishes.
    return {"team_id": team_id, "deletion_pending": op.confirm_delete}


@router.post("/{team_id}/leave")
def leave(team_id: int, request: LeaveRequest, claims=Depends(verify_firebase_token), db: Session = Depends(get_db)):
    actor = current_actor(claims, db)
    team = lock_team(db, models.Team.id == team_id)
    op_id = str(request.operation_id)
    previous = db.get(models.TeamLeaveOperation, op_id)
    if previous is not None:
        return operation_result(previous, actor.id, team_id, request)
    member, remaining = members_for_leave(db, team, actor, lock=True)
    is_last = not remaining
    if is_last != request.confirm_delete:
        raise HTTPException(409, "Team membership changed; confirm again")
    # Availability changes hold a shared team lock while they close the gate.
    # An exclusive leave cannot revoke the target needed to resume that Editor.
    pending = db.query(models.WorkEditorAvailability.operation_id).join(
        models.WorkWorkspaceProvisioning,
        models.WorkWorkspaceProvisioning.workspace_id == models.WorkEditorAvailability.workspace_id,
    ).filter(models.WorkWorkspaceProvisioning.team_id == team_id,
             models.WorkEditorAvailability.state != "RESUMED")
    if not is_last:
        pending = pending.filter(models.WorkWorkspaceProvisioning.member_id == actor.id)
    if is_last and pending.first() is not None:
        from app.team_cleanup import CleanupPending, _inventory
        try:
            _inventory(db, team_id)
        except CleanupPending:
            raise HTTPException(409, "Editor state is unconfirmed") from None
    elif pending.first() is not None:
        raise HTTPException(409, "Resume the affected Editor before leaving the team")
    if member.role == "owner" and remaining:
        successor = remaining.get(request.successor_id)
        if successor is None:
            raise HTTPException(409, "Select a current team member as successor")
        successor.role = "owner"
    elif request.successor_id is not None:
        raise HTTPException(409, "Owner transfer does not apply")

    op = models.TeamLeaveOperation(operation_id=op_id, user_id=actor.id, team_id=team_id,
                                   confirm_delete=request.confirm_delete, successor_id=request.successor_id,
                                   deletion_pending=is_last)
    # 同一IDが別チームで競合しても、担当解除や権限失効をコミットしない。
    db.add(op)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        previous = db.get(models.TeamLeaveOperation, op_id)
        if previous is None:
            raise
        return operation_result(previous, actor.id, team_id, request)
    revoke_team_access(db, team_id, actor.id)
    db.delete(member)
    if is_last:
        team.deleting = True
    db.commit()
    return operation_result(op, actor.id, team_id, request)
