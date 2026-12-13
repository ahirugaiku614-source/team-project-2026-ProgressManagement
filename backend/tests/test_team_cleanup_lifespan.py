import asyncio
import importlib
import os
import unittest
from threading import Event
from unittest.mock import Mock, patch

from fastapi import FastAPI
from sqlalchemy.orm import sessionmaker

from test_projects import close_test_engine, database, test_engine
from app.provisioner_rpc import RemoteProvisionerDriver
from app.provisioning_jobs import ProvisioningRunner
from app.workspace_bootstrap import install_backend
from app.workspace_provisioner import ProvisioningPolicy, WorkspaceProvisioner


class CleanupLifespanTests(unittest.TestCase):
    def test_management_lifespan_dispatches_with_configured_provisioner(self):
        engine = test_engine()
        self.addCleanup(close_test_engine, engine)
        with patch.object(database, "engine", engine), patch("firebase_admin._apps", {"fixture": object()}):
            main = importlib.import_module("app.main")
        app = FastAPI(lifespan=main.lifespan)
        provisioner = WorkspaceProvisioner(Mock(spec=RemoteProvisionerDriver),
            policy=ProvisioningPolicy(max_per_member=4, max_total=8), asynchronous=True)
        observed = Event()
        received = []

        def record_cleanup(db, worker_provisioner):
            received.append(worker_provisioner)
            observed.set()

        async def exercise():
            async with app.router.lifespan_context(app):
                self.assertTrue(app.state.has_provisioning_runner)
                self.assertTrue(await asyncio.to_thread(observed.wait, 3))

        with patch.dict(os.environ, PHASE1_LEASE_BACKEND_ONLY="0"), \
                patch.object(database, "SessionLocal", sessionmaker(engine)), \
                patch.object(database, "warm_postgres_pool", return_value=0), \
                patch.object(main, "MessageRetentionScheduler"), \
                patch.object(provisioner, "reconcile_on_startup"), \
                patch("app.provisioning_jobs.process_one"), \
                patch("app.team_cleanup.process_cleanup", side_effect=record_cleanup), \
                patch("app.provisioning_jobs.ProvisioningRunner", wraps=ProvisioningRunner) as runners:
            install_backend(app, main.get_project_team_member, [], enabled=True,
                            gateway_enabled=True, provisioner=provisioner, collector_templates={})
            asyncio.run(exercise())
            runners.assert_called_once_with(provisioner, database.SessionLocal)
        self.assertTrue(all(p is provisioner for p in received))

    def test_lease_only_lifespan_has_no_cleanup_worker(self):
        app = FastAPI()
        async def exercise():
            async with app.router.lifespan_context(app):
                self.assertFalse(getattr(app.state, "has_provisioning_runner", False))

        with patch.dict(os.environ, PHASE1_LEASE_BACKEND_ONLY="1"), \
                patch.object(database, "warm_postgres_pool", return_value=0), \
                patch("app.provisioning_jobs.ProvisioningRunner") as runners:
            install_backend(app, lambda: None, [], enabled=True, gateway_enabled=True)
            asyncio.run(exercise())
            runners.assert_not_called()
