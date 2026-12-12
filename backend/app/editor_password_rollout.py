"""既存READY Editorのパスワード反映前の照合。設定やデータを変更する操作は持たない。"""
import argparse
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
    if driver is not None:
        try:
            receipt = driver.lookup(WorkspaceProvisioner(driver)._build_spec(basis))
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
    args = parser.parse_args()
    if args.generation < 1:
        parser.error("世代には正の値が必要です")
    try:
        driver = None
        if args.settings:
            settings = json.loads(private_bytes(args.settings, 65536))
            driver = build_remote_provisioner_driver(settings["provisioner"], enabled=True)
        with SessionLocal() as db:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            report = inspect_ready(db, str(args.workspace), str(args.basis), args.generation,
                                   str(args.request), driver)
            if args.compare_binding and report["db_binding_sha256"] != args.compare_binding:
                report["blockers"].append("DB_BINDING_CHANGED")
    except (OSError, ValueError, KeyError, ProviderUnavailable, SQLAlchemyError):
        print("事前確認を完了できません。切替は保留です。")
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 2 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
