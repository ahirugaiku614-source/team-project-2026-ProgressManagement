"""既存READY Editorのパスワード反映前の照合。設定やデータを変更する操作は持たない。"""
import argparse
from dataclasses import replace
from app.provisioner_rpc import PersonalCredential
from datetime import datetime, timezone
import hashlib
import json
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app import models
from app.submission_provider import ProviderUnavailable
from app.submission_scope import TargetConflict, TargetForbidden, TargetInvalid
from app.submission_targets import resolve_submission_target
from app.workspace_provisioner import WorkspaceProvisioner


def inspect_ready(db, workspace, basis_id, generation, request_id, driver=None):
    """元要求と不変基準を確認する。オペレーターの自己申告だけで切替許可を返さない。"""
    row = db.get(models.WorkWorkspaceProvisioning, workspace, populate_existing=True)
    basis = db.get(models.WorkBasis, basis_id, populate_existing=True)
    revision = db.get(models.WorkWorkspaceRevision, workspace, populate_existing=True)
    report = {"workspace": workspace, "basis": basis_id, "generation": generation,
              "request": request_id, "db_binding_sha256": None, "active_sessions": None,
              "lookup_matches": None, "blockers": []}
    issues = report["blockers"]
    if row is None or row.state != "READY" or row.failure_code or row.retired_at is not None:
        issues.append("EDITOR_NOT_READY")
        return report
    scope = ("member_id", "team_id", "project_id", "task_id", "workspace_id", "source_generation")
    if (basis is None or basis.state != "ACTIVE" or basis.id != row.basis_id
            or row.source_generation != generation or revision is None or revision.generation != generation
            or any(getattr(row, field) != getattr(basis, field) for field in scope)):
        issues.append("BINDING_MISMATCH")
        return report
    operation = db.scalar(select(models.WorkEnvironmentOperation.id).filter_by(
        request_id=request_id, member_id=row.member_id, team_id=row.team_id,
        project_id=row.project_id, task_id=row.task_id, result_basis_id=basis.id, state="CONFIRMED"))
    if (operation is None or row.editor_route_path != f"/code-server/{workspace}/"
            or not all((row.container_name, row.editor_upstream, row.collector_endpoint))):
        issues.append("PROVENANCE_MISMATCH")
        return report
    try:
        target = resolve_submission_target(db, db.get(models.User, row.member_id),
            team_id=row.team_id, project_id=row.project_id, task_id=row.task_id)
    except (TargetConflict, TargetForbidden, TargetInvalid):
        issues.append("ASSIGNMENT_OR_MEMBERSHIP_CHANGED")
        return report
    if target.folder_path != basis.folder_path:
        issues.append("FOLDER_BINDING_CHANGED")
        return report
    fields = [getattr(row, key) for key in scope] + [
        basis.id, basis.base_commit, basis.folder_path, basis.binding_version, basis.policy_version,
        row.editor_route_path, row.editor_upstream, row.collector_endpoint, row.container_name, request_id,
    ]
    report["db_binding_sha256"] = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
    sessions = db.query(models.WorkEditingSession.id).filter(
        models.WorkEditingSession.basis_id == basis_id,
        models.WorkEditingSession.revoked_at.is_(None),
        models.WorkEditingSession.expires_at > datetime.now(timezone.utc).replace(tzinfo=None)).count()
    report["active_sessions"] = sessions
    if sessions:
        issues.append("ACTIVE_EDITING_SESSION")
    slot = db.scalar(select(models.EditorPasswordSlot).filter_by(workspace_id=workspace, generation=generation))
    spec = WorkspaceProvisioner(driver)._build_spec(basis)
    if slot is not None:
        account = db.get(models.EditorPasswordAccount, row.member_id)
        if account is None or slot.user_id != row.member_id or slot.request_id != request_id:
            issues.append("CREDENTIAL_BINDING_MISMATCH")
            return report
        version = slot.version
        report.update(assigned_version=version, current_version=account.version, slot_state=slot.state)
        from app.editor_password_store import deployment_version
        report["deployed_version"] = deployment_version(db, slot)
        spec = replace(spec, credential=PersonalCredential(request_id, report["deployed_version"]))
    if driver is not None:
        try:
            receipt = driver.lookup(spec)
        except (ProviderUnavailable, ValueError, OSError):
            receipt = None
        report["lookup_matches"] = bool(receipt and receipt.container_name == row.container_name
            and receipt.collector_endpoint == row.collector_endpoint
            and receipt.editor_upstream.removeprefix("http://").removeprefix("ws://")
                == row.editor_upstream.removeprefix("ws://"))
    if not report["lookup_matches"]:
        issues.append("SIGNED_LOOKUP_UNVERIFIED")
    # LOOKUPとDBは、ブラウザーのdirty状態・未終了操作・保存ファイルのハッシュを証明しない。
    issues.extend(["RUNTIME_QUIESCENCE_UNVERIFIED", "SAVED_FILES_UNVERIFIED",
                   "EXISTING_EDITOR_ROUTE_ISOLATION_UNVERIFIED"])
    return report


def main():
    from app.db.database import SessionLocal
    from app.provisioner_runtime import build_remote_provisioner_driver
    from app.workspace_bootstrap import private_bytes

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=UUID)
    parser.add_argument("--basis", required=True, type=UUID)
    parser.add_argument("--generation", required=True, type=int)
    parser.add_argument("--request", required=True, type=UUID)
    parser.add_argument("--settings", help="既存の管理設定。指定時のみ署名付きLOOKUPを追加する。")
    parser.add_argument("--compare-binding", help="前回のdb_binding_sha256。保存ファイルの照合とは別に扱う。")
    parser.add_argument("--credential-version", type=int, help="接続停止の対象資格情報版")
    parser.add_argument("--rollout", choices=("inspect","status","apply","stop"),
                        help="専用bridgeの管理操作。省略時は従来の読取り専用照合")
    parser.add_argument("--operation-id", type=UUID)
    parser.add_argument("--container-id", help="配備時の独立記録で照合した完全コンテナID")
    parser.add_argument("--files", help="inspectで取得した保存ファイル目録のSHA-256")
    parser.add_argument("--quiescent",action="store_true",help="未保存編集と処理中操作がないことを現地確認済み")
    args = parser.parse_args()
    if args.rollout:
        import re
        if not args.operation_id or not args.settings or not re.fullmatch("[0-9a-f]{64}", args.container_id or ""):
            parser.error("操作ID・管理設定・完全コンテナIDが必要です")
        if args.rollout == "stop" and (args.credential_version or 0) < 1:
            parser.error("停止する資格情報版を指定してください")
        if args.rollout=="apply" and not (args.quiescent and args.compare_binding and args.files):
            parser.error("事前照合結果と作業停止の確認が必要です")
        for name in ("workspace","basis","request","operation_id"):
            setattr(args,name,str(getattr(args,name)))
        args.binding=args.compare_binding
    if args.generation < 1:
        parser.error("世代には正の値が必要です")
    try:
        driver = None
        if args.settings:
            settings = json.loads(private_bytes(args.settings, 65536))
            driver = build_remote_provisioner_driver(settings["provisioner"], enabled=True)
        if args.rollout:
            import os
            from app.editor_password_store import load_key
            from app.ready_password_apply import run
            with SessionLocal() as db:
                if args.rollout=="apply":
                    key=load_key(os.environ.get("EDITOR_PASSWORD_KEY_FILE",""))
                    with db.begin():
                        run(db,driver,"reserve",args,key)
                    with db.begin():
                        report=run(db,driver,"apply",args,key)
                elif args.rollout == "stop":
                    with db.begin():
                        report = run(db, driver, "stop", args)
                else:
                    report=run(db,driver,args.rollout,args)
            print(json.dumps(report,ensure_ascii=False))
            return 0
        with SessionLocal() as db:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            report = inspect_ready(db, str(args.workspace), str(args.basis), args.generation,
                                   str(args.request), driver)
            if args.compare_binding and report["db_binding_sha256"] != args.compare_binding:
                report["blockers"].append("DB_BINDING_CHANGED")
    except Exception:
        # RPC例外の本文やSQLパラメータを表示しない。書込み結果は同じ操作IDで照会する。
        print("照合を完了できません。同じ操作IDで状態を確認してください。")
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 2 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
