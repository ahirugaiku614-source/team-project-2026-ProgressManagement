import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ComposeConfigTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("docker"), "Docker CLI is required for Compose validation")
    def test_backend_and_database_receive_matching_configuration(self):
        # Explicit empty env file and synthetic values: never load the real .env.
        env = dict(
            os.environ,
            POSTGRES_USER="test_user",
            POSTGRES_PASSWORD="test@:/#%$ password",
            POSTGRES_DB="test_db",
            DEV_POSTGRES_ADMIN_USER="test_dev_admin",
            DEV_POSTGRES_ADMIN_PASSWORD="test-dev-admin-only",
            DEV_POSTGRES_APP_USER="test_dev_app",
            DEV_POSTGRES_APP_PASSWORD="test-dev-app-only",
            DEV_POSTGRES_DB="test_dev_db",
            CODE_SERVER_PASSWORD="test-code-server-only",
        )
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "empty.env"
            env_file.write_text("", encoding="utf-8")
            result = subprocess.run(
                ["docker", "compose", "--env-file", str(env_file), "config", "--format", "json"],
                cwd=Path(__file__).parents[2], env=env, capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, "Compose config validation failed")
        services = json.loads(result.stdout)["services"]
        backend = services["backend"]["environment"]
        dev_db = services["db_dev"]["environment"]
        app_env = {
            "POSTGRES_USER": "DEV_POSTGRES_APP_USER",
            "POSTGRES_PASSWORD": "DEV_POSTGRES_APP_PASSWORD",
            "POSTGRES_DB": "DEV_POSTGRES_DB",
        }
        for name, source in app_env.items():
            self.assertEqual(backend[name], env[source], name)
            # Rendered Compose config escapes $ as $$ so it can be reused as YAML.
            self.assertEqual(backend[name].replace("$$", "$"), env[source], name)
        self.assertEqual(backend["POSTGRES_HOST"], "db_dev")
        self.assertEqual(backend["POSTGRES_PORT"], "5432")
        self.assertEqual(dev_db["POSTGRES_USER"], env["DEV_POSTGRES_ADMIN_USER"])
        self.assertEqual(dev_db["POSTGRES_DB"], env["DEV_POSTGRES_DB"])
        self.assertNotEqual(backend["POSTGRES_USER"], dev_db["POSTGRES_USER"])
        self.assertIn("db_dev", services["backend"]["depends_on"])
        self.assertNotIn("db", services["backend"]["depends_on"])
        self.assertTrue(any(
            m.get("source") == "postgres_data"
            for m in services["db"]["volumes"]
        ))
        self.assertTrue(any(
            m.get("source") == "postgres_dev_data"
            for m in services["db_dev"]["volumes"]
        ))
        self.assertEqual(backend["PROJECT_STORAGE_ROOT"], "/var/lib/team-projects")
        mounts = services["backend"]["volumes"]
        self.assertTrue(any(m["type"] == "volume" and m["source"] == "project_storage"
                            and m["target"] == "/var/lib/team-projects" for m in mounts))
        for name in ("frontend", "code-server"):
            self.assertFalse(any(m.get("source") == "project_storage" for m in services[name]["volumes"]))
