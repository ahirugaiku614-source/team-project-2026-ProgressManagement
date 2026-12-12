"""管理backend内で、指定した元要求のUNKNOWNだけを一度照合・復旧する。"""
import argparse
import json
from uuid import UUID

from app.db.database import SessionLocal
from app.provisioner_runtime import build_remote_provisioner_driver
from app.provisioning_jobs import process_one
from app.workspace_bootstrap import private_bytes
from app.workspace_provisioner import WorkspaceProvisioner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings', required=True, help='管理backendの所有者限定設定')
    parser.add_argument('--workspace', required=True, type=UUID)
    parser.add_argument('--request', required=True, type=UUID)
    args = parser.parse_args()
    config = json.loads(private_bytes(args.settings, 65536))
    driver = build_remote_provisioner_driver(config['provisioner'], enabled=True)
    with SessionLocal() as db:
        completed = process_one(WorkspaceProvisioner(driver, asynchronous=True), db,
                                recovery=(str(args.workspace), str(args.request)))
    return 0 if completed else 1


if __name__ == '__main__':
    raise SystemExit(main())
