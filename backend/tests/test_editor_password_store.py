"""合成SQLiteで割当・暗号化を検証する。製品の同時更新はPostgreSQLの行ロックで直列化する。"""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import models
from app.editor_password_store import (
    EditorPasswordError, POOL_SIZE, allocate, application_state, configure, mark_applied, status,
)


class EditorPasswordStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = Session(create_engine("sqlite://"))
        self.addCleanup(self.db.close)
        for table in (models.User, models.EditorPasswordAccount, models.EditorPasswordSlot):
            table.__table__.create(self.db.get_bind())
        self.db.add(models.User(id=1, firebase_uid="fixture", email="user@example.invalid"))
        self.db.commit()
        self.key = os.urandom(32)
        self.password = "editor-fixture-only"
        self.assertFalse(status(self.db, 1)["configured"])
        self.assertEqual(configure(self.db, 1, self.password, 0, "initialize", self.key),
                         {"configured": True, "available": POOL_SIZE, "version": 1})

    def allocate(self):
        args = (1, str(uuid4()), 1, str(uuid4()), self.key)
        return args, allocate(self.db, *args)[1]

    def test_distinct_salts_and_idempotent_scope(self):
        args, first = self.allocate()
        _, second = self.allocate()
        self.assertNotEqual(first.split("$")[4], second.split("$")[4])
        for phc in (first, second):
            self.assertTrue(phc.startswith("$argon2id$v=19$"))
            Argon2id.verify_phc_encoded(self.password.encode(), phc)
        self.assertEqual(allocate(self.db, *args), (1, first))
        with self.assertRaisesRegex(EditorPasswordError, "TARGET_MISMATCH"):
            allocate(self.db, 1, args[1], 2, args[3], self.key)
        self.assertEqual(status(self.db, 1)["available"], POOL_SIZE - 2)

    def test_authenticated_ciphertext_cannot_be_relocated(self):
        first, _ = self.allocate()
        second, _ = self.allocate()
        slot = self.db.query(models.EditorPasswordSlot).filter_by(request_id=first[3]).one()
        other = self.db.query(models.EditorPasswordSlot).filter_by(request_id=second[3]).one()
        self.assertNotIn(b"$argon2id", slot.ciphertext)
        self.assertNotIn(self.password.encode(), slot.ciphertext)
        slot.ciphertext = other.ciphertext
        self.db.flush()
        with self.assertRaisesRegex(EditorPasswordError, "UNAVAILABLE"):
            allocate(self.db, *first)

    def test_refill_reset_and_stale_request(self):
        args, _ = self.allocate()
        self.assertEqual(application_state(self.db, *args[:3]), "pending")
        with self.assertRaisesRegex(EditorPasswordError, "TARGET_MISMATCH"):
            mark_applied(self.db, *args[:3], str(uuid4()), 1)
        mark_applied(self.db, *args[:4], 1)
        self.assertEqual(application_state(self.db, *args[:3]), "applied")
        for _ in range(POOL_SIZE - 1):
            self.allocate()
        with self.assertRaisesRegex(EditorPasswordError, "REFILL_REQUIRED"):
            self.allocate()
        with self.assertRaisesRegex(EditorPasswordError, "DENIED"):
            configure(self.db, 1, "different-value", 1, "refill", self.key)
        for _ in range(2):
            self.assertEqual(configure(self.db, 1, self.password, 1, "refill", self.key)["available"], POOL_SIZE)
        configure(self.db, 1, "new-value-for-editor", 1, "reset", self.key)
        self.assertEqual(application_state(self.db, *args[:3]), "pending")
        with self.assertRaisesRegex(EditorPasswordError, "VERSION_CONFLICT"):
            mark_applied(self.db, *args[:4], 1)
        with self.assertRaisesRegex(EditorPasswordError, "VERSION_CONFLICT"):
            allocate(self.db, *args)
        with self.assertRaisesRegex(EditorPasswordError, "VERSION_CONFLICT"):
            configure(self.db, 1, self.password, 1, "reset", self.key)
        for slot in self.db.query(models.EditorPasswordSlot).filter_by(version=1):
            self.assertEqual((slot.state, slot.ciphertext), ("PENDING_RESET", None))


class EditorPasswordConcurrencyTests(unittest.TestCase):
    def test_sqlite_competing_writers(self):
        with TemporaryDirectory() as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "fixture.db").as_posix())
            try:
                with engine.begin() as conn:
                    for table in (models.User, models.EditorPasswordAccount, models.EditorPasswordSlot):
                        table.__table__.create(conn)
                    conn.execute(models.User.__table__.insert().values(
                        id=1, firebase_uid="fixture", email="fixture@example.invalid"))
                self.check_competing_writers(engine)
            finally:
                engine.dispose()

    @unittest.skipUnless(os.environ.get("EDITOR_PASSWORD_TEST_POSTGRES"), "専用合成PostgreSQLが必要")
    def test_migration_and_concurrent_initialize_allocate(self):
        url = make_url(os.environ["EDITOR_PASSWORD_TEST_POSTGRES"])
        self.assertEqual(url.get_backend_name(), "postgresql")
        self.assertTrue(url.database and url.database.startswith("editor_password_synthetic_"))
        engine = create_engine(url, pool_size=3)
        self.addCleanup(engine.dispose)
        schema = "password_test_" + uuid4().hex
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA " + schema))

        def cleanup():
            with engine.begin() as conn:
                conn.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        self.addCleanup(cleanup)
        search = text("SET LOCAL search_path TO " + schema)
        with engine.begin() as conn:
            conn.execute(search)
            models.User.__table__.create(conn)
            conn.execute(models.User.__table__.insert().values(
                id=1, firebase_uid="fixture", email="fixture@example.invalid"))
            script = (Path(__file__).parents[1] / "migrations" / "018_editor_passwords.sql").read_text("utf-8")
            # 専用schemaの一つのトランザクションでSQL定義を適用する。
            for statement in script.split(";"):
                if statement.strip() not in {"", "BEGIN", "COMMIT"}:
                    conn.exec_driver_sql(statement)
        self.check_competing_writers(engine, search)

    def check_competing_writers(self, engine, search=None):
        key = os.urandom(32)
        def concurrent(operation):
            barrier = Barrier(2)
            def invoke():
                with Session(engine) as db, db.begin():
                    if search is not None:
                        db.execute(search)
                        db.execute(text("SET LOCAL lock_timeout TO '5s'"))
                    barrier.wait(5)
                    try:
                        return operation(db)
                    except EditorPasswordError as exc:
                        return exc.code
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(invoke) for _ in range(2)]
                return [future.result(timeout=10) for future in futures]

        setup = concurrent(lambda db: configure(db, 1, "example-only-setup", 0, "initialize", key))
        self.assertCountEqual(setup, [{"configured": True, "available": POOL_SIZE, "version": 1},
                                     "EDITOR_PASSWORD_VERSION_CONFLICT"])
        args = (1, str(uuid4()), 1, str(uuid4()), key)
        assigned = concurrent(lambda db: allocate(db, *args))
        self.assertIsInstance(assigned[0], tuple)
        self.assertTrue(assigned[0] == assigned[1])
        with Session(engine) as db:
            if search is not None:
                db.execute(search)
            self.assertEqual(status(db, 1)["available"], POOL_SIZE - 1)
