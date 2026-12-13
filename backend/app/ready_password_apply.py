"""管理CLI用の反映台帳。旧割当をPENDING_RESETに保ったまま新版を一件予約する。"""
from dataclasses import replace
from datetime import datetime
import re
from sqlalchemy import select

from app import models
from app.editor_password_rollout import inspect_ready
from app.editor_password_store import _aad, _locked_account, _open, _seal, deployment_version
from app.provisioner_rpc import PersonalCredential
from app.submissions import lock_target_readonly
from app.workspace_provisioner import WorkspaceProvisioner


class RolloutBlocked(Exception):
    pass


def check(condition, reason):
    if not condition:
        raise RolloutBlocked(reason)


def envelope_aad(op):
    return _aad("rollout",op.operation_id,op.slot_id,op.target_version,op.container_id,op.binding,op.files)


def reserve(db,slot,account,operation_id,container,binding,files,key):
    op=db.get(models.EditorPasswordRollout,operation_id,populate_existing=True)
    identity=(slot.id,account.version,container,binding,files)
    if op:
        check((op.slot_id,op.target_version,op.container_id,op.binding,op.files)==identity,"OPERATION_MISMATCH")
        return op
    other=db.scalar(select(models.EditorPasswordRollout.operation_id).filter_by(
        slot_id=slot.id,target_version=account.version))
    check(other is None,"USE_ORIGINAL_ROLLOUT_OPERATION")
    available=db.scalar(select(models.EditorPasswordSlot).filter_by(user_id=slot.user_id,
        version=account.version,state="AVAILABLE").order_by(models.EditorPasswordSlot.id).limit(1))
    check(available is not None,"EDITOR_PASSWORD_REFILL_REQUIRED")
    value=_open(key,_aad("available",slot.user_id,available.version,available.id),available.ciphertext)
    op=models.EditorPasswordRollout(operation_id=operation_id,slot_id=slot.id,
        target_version=account.version,deployed_version=deployment_version(db,slot),
        state="RESERVED",container_id=container,binding=binding,files=files)
    op.envelope=_seal(key,envelope_aad(op),value)
    db.delete(available)
    db.add(op)
    db.flush()
    return op


def run(db,driver,mode,args,key=None):
    row=db.get(models.WorkWorkspaceProvisioning,args.workspace)
    check(row is not None,"EDITOR_NOT_READY")
    check(row.basis_id == args.basis, "BINDING_CHANGED")
    if mode in ("inspect", "status"):
        account = db.get(models.EditorPasswordAccount, row.member_id)
    else:
        account = _locked_account(db, row.member_id)
    check(account is not None,"PASSWORD_NOT_CONFIGURED")
    lock_target_readonly(db,db.get(models.User,row.member_id),row.team_id,row.project_id,row.task_id)
    slot=db.scalar(select(models.EditorPasswordSlot).filter_by(workspace_id=args.workspace,
        generation=args.generation,user_id=row.member_id,request_id=args.request))
    check(slot is not None,"PERSONAL_EDITOR_REQUIRED")
    op=db.get(models.EditorPasswordRollout,args.operation_id,populate_existing=True)
    if op:
        check(op.slot_id==slot.id and op.container_id==args.container_id,"OPERATION_MISMATCH")
    if mode == "stop":
        check(row.state == "READY" and row.source_generation == args.generation, "BINDING_CHANGED")
        check(op is not None and op.state == "APPLIED" and slot.state == "APPLIED"
              and args.credential_version == op.target_version == slot.version == account.version,
              "STOP_TARGET_MISMATCH")
        if op.stopped_at is None:
            op.stopped_at = datetime.utcnow()
            db.query(models.WorkEditingSession).filter_by(
                basis_id=row.basis_id, member_id=row.member_id, revoked_at=None,
            ).update({"revoked_at": op.stopped_at}, synchronize_session=False)
            db.flush()
        return {"operation_id": op.operation_id, "state": "STOPPED", "version": op.target_version}
    if mode == "status" and op and op.stopped_at is not None:
        return {"operation_id": op.operation_id, "state": "STOPPED", "version": op.target_version}
    if mode=="status" and op and op.state=="APPLIED":
        return {"operation_id":op.operation_id,"state":"APPLIED","version":op.target_version,
                "current_version":account.version}
    if mode=="status":
        if op is None:
            return {"operation_id":args.operation_id,"state":"NOT_RESERVED"}
        basis=db.get(models.WorkBasis,args.basis)
        check(basis is not None and row.basis_id==basis.id,"BINDING_CHANGED")
        spec=replace(WorkspaceProvisioner(driver)._build_spec(basis),
                     credential=PersonalCredential(args.request,op.deployed_version))
        return driver.password_rollout("PASSWORD_STATUS",spec,{"operation_id":args.operation_id,
            "container_id":op.container_id,"target_version":op.target_version,"files":op.files,"binding":op.binding})
    check(slot.state=="PENDING_RESET" and account.version>slot.version,"GATE_NOT_CLOSED")
    resuming=op is not None and mode in ("reserve","apply")
    report=inspect_ready(db,args.workspace,args.basis,args.generation,args.request,None if resuming else driver)
    outstanding={"SAVED_FILES_UNVERIFIED","RUNTIME_QUIESCENCE_UNVERIFIED","EXISTING_EDITOR_ROUTE_ISOLATION_UNVERIFIED"}
    if resuming:
        outstanding.add("SIGNED_LOOKUP_UNVERIFIED")
    check(set(report["blockers"])==outstanding,"PRECHECK_FAILED")
    pending=db.scalar(select(models.WorkEnvironmentOperation.id).filter_by(member_id=row.member_id,
        team_id=row.team_id,project_id=row.project_id,task_id=row.task_id)
        .where(models.WorkEnvironmentOperation.state.notin_(("CONFIRMED","FAILED"))).limit(1))
    check(pending is None,"PREPARATION_IN_PROGRESS")
    basis=db.get(models.WorkBasis,args.basis)
    spec=replace(WorkspaceProvisioner(driver)._build_spec(basis),
                 credential=PersonalCredential(args.request,report["deployed_version"]))
    params={"operation_id":args.operation_id,"container_id":args.container_id,"target_version":account.version}
    if resuming:
        files=op.files
    else:
        reply=driver.password_rollout("PASSWORD_INSPECT",spec,params)
        files=reply.get("files")
    check(isinstance(files,str) and re.fullmatch("[0-9a-f]{64}",files),"INVALID_FILE_EVIDENCE")
    if mode=="inspect":
        return {"operation_id":args.operation_id,"container_id":args.container_id,"files":files,
                "binding":report["db_binding_sha256"],"deployed_version":spec.credential.version,
                "current_version":account.version,"active_sessions":0,
                "operator_confirmation_required":["NO_UNSAVED_EDITS","NO_ACTIVE_OPERATIONS"]}
    check(args.quiescent and args.files==files and args.binding==report["db_binding_sha256"],"EVIDENCE_MISMATCH")
    if mode=="reserve":
        op=reserve(db,slot,account,args.operation_id,args.container_id,args.binding,files,key)
        return {"operation_id":op.operation_id,"state":op.state}
    check(op is not None and op.state=="RESERVED" and op.target_version==account.version
          and op.files==files and op.binding==args.binding,"RESERVATION_MISMATCH")
    value=_open(key,envelope_aad(op),op.envelope)
    params.update(binding=op.binding,files=op.files,phc=value)
    reply=driver.password_rollout("PASSWORD_APPLY",spec,params)
    check(reply.get("state")=="VERIFIED" and reply.get("files")==files,"RUNTIME_UNVERIFIED")
    db.expire_all()
    after=inspect_ready(db,args.workspace,args.basis,args.generation,args.request,driver)
    check(set(after["blockers"])==outstanding-{"SIGNED_LOOKUP_UNVERIFIED"} and after["lookup_matches"]
          and after["db_binding_sha256"]==op.binding and after["assigned_version"]==report["assigned_version"]
          and after["deployed_version"]==spec.credential.version and after["current_version"]==op.target_version
          and op.state=="RESERVED" and op.container_id==reply["container_id"]
          and slot.state=="PENDING_RESET" and op.slot_id==slot.id
          and op.target_version==account.version,"BINDING_CHANGED")
    slot.version=account.version
    slot.ciphertext=_seal(key,_aad("assigned",slot.user_id,slot.version,slot.id,
        slot.workspace_id,slot.generation,slot.request_id),value)
    slot.state="APPLIED"
    op.state="APPLIED"
    op.envelope=None
    db.flush()
    return {"operation_id":op.operation_id,"state":"APPLIED","version":op.target_version}
