import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

from app.project_storage import ProjectStorage, StorageConflict


@unittest.skipUnless(sys.platform == "linux", "Linux directory descriptor semantics")
class ProjectCleanupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.storage = ProjectStorage(str(self.root))
        self.op = str(uuid.uuid4())
        self.projects = self.root / "projects"
        for project in (1, 2):
            self.storage.initialize(project, 9)
            path = self.projects / str(project) / "workspaces/9/work.txt"
            path.write_text(f"saved-{project}", encoding="ascii")
        self.target = self.projects / "1"
        self.sibling = self.projects / "2/workspaces/9/work.txt"
        self.original_sibling = self.sibling.stat()
        self.pins = self.storage.cleanup_project(1, self.op)

    def tearDown(self):
        self.assertTrue(os.path.samestat(self.original_sibling, self.sibling.stat()))
        self.assertEqual(self.sibling.read_text(encoding="ascii"), "saved-2")
        self.assertEqual(self.storage.status(2, 9)["repository_state"], "ready")

    def apply(self):
        return self.storage.cleanup_project(1, self.op, self.pins)

    def test_bound_cleanup_after_response_loss(self):
        self.apply()
        self.assertFalse(self.target.exists())
        with patch.object(self.storage, "_publish", side_effect=AssertionError), \
                patch.object(self.storage, "_cleanup_tree", side_effect=AssertionError):
            self.assertEqual(self.apply(), self.pins)

    def test_resume_after_quarantine(self):
        publish = self.storage._publish

        def interrupted(*args):
            publish(*args)
            raise InterruptedError

        with patch.object(self.storage, "_publish", side_effect=interrupted), self.assertRaises(InterruptedError):
            self.apply()
        self.assertFalse(self.target.exists())
        self.storage = ProjectStorage(str(self.root))
        self.assertEqual(self.apply(), self.pins)

    def test_resume_partial_removal(self):
        clean = self.storage._cleanup_tree

        def interrupted(fd, mount, *, remove=False):
            if remove:
                os.unlink("workspaces/9/work.txt", dir_fd=fd)
                raise InterruptedError
            return clean(fd, mount)

        with patch.object(self.storage, "_cleanup_tree", side_effect=interrupted), self.assertRaises(InterruptedError):
            self.apply()
        self.assertEqual(self.apply(), self.pins)
        self.assertFalse(self.target.exists())

    def test_missing_source_without_receipt(self):
        moved = self.projects / "preserved"
        self.target.rename(moved)
        with self.assertRaises(StorageConflict):
            self.apply()
        self.assertEqual((moved / "workspaces/9/work.txt").read_text(), "saved-1")

    def test_reject_different_binding_and_recreated_directory(self):
        for project, operation in [(2, self.op), (1, str(uuid.uuid4()))]:
            with self.subTest(project=project), self.assertRaises(StorageConflict):
                self.storage.cleanup_project(project, operation, self.pins)
        self.apply()
        self.storage.initialize(1, 9)
        with self.assertRaises(StorageConflict):
            self.apply()
        self.assertEqual(self.storage.status(1, 9)["workspace_state"], "ready")

    def test_reject_unowned_directory_link_and_hardlink(self):
        extra = self.target / "unknown"
        extra.mkdir()
        with self.assertRaises(StorageConflict):
            self.apply()
        extra.rmdir()
        entry = self.target / "workspaces/9/other"
        entry.symlink_to(self.sibling)
        with self.assertRaises(StorageConflict):
            self.apply()
        entry.unlink()
        os.link(self.sibling, entry)
        try:
            with self.assertRaises(StorageConflict):
                self.apply()
            self.assertTrue(entry.samefile(self.sibling))
        finally:
            entry.unlink()
        self.assertTrue(self.target.is_dir())

    def test_absent_asset_never_removes_later_replacement(self):
        pins = self.storage.cleanup_project(3, self.op)
        self.assertIsNone(pins["target"])
        self.assertEqual(self.storage.cleanup_project(3, self.op, pins), pins)
        self.storage.initialize(3)
        with self.assertRaises(StorageConflict):
            self.storage.cleanup_project(3, self.op, pins)
        self.assertEqual(self.storage.status(3)["repository_state"], "ready")
