"""Landlock後のmount ID確認を検査する。実コレクター再試行や利用者コード実行はしない。"""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

# 固定worker入口はimport時にも環境を消去する。試験の親だけを保存・復元し、
# 実子プロセスの資格情報消去は変更しない。Linux試験の承認フラグも失わせない。
with patch.dict(os.environ):
    from app.managed_worker import mount_id


class MountIdentityTests(unittest.TestCase):
    def test_mount_identity_uses_binary_without_lazy_codec_import(self):
        def binary_only(path, mode='r', **kwargs):
            self.assertEqual(path, '/proc/self/fdinfo/7')
            self.assertEqual(mode, 'rb')
            self.assertNotIn('encoding', kwargs)
            return io.BytesIO(b'pos:\t0\nmnt_id:\t123\n')
        with patch('builtins.open', side_effect=binary_only):
            self.assertEqual(mount_id(7), 123)

    def test_missing_mount_identity_is_rejected(self):
        with patch('builtins.open', return_value=io.BytesIO(b'pos:\t0\n')):
            with self.assertRaises(RuntimeError):
                mount_id(7)


@unittest.skipUnless(sys.platform == 'linux' and
                     os.environ.get('STAGE10_SYNTHETIC_NATIVE') == 'approved' and
                     os.environ.get('STAGE11_READONLY_COLLECTION_ROOT'),
                     'Requires approved isolated Linux read-only fixture')
class NativeReadonlyCollectionTests(unittest.TestCase):
    def test_real_landlock_readonly_collection_completes(self):
        from app.managed_process import ManagedProcess
        root = Path(os.environ['STAGE11_READONLY_COLLECTION_ROOT'])
        self.assertTrue(root.is_absolute() and not root.is_symlink())
        self.assertEqual(root.stat().st_uid, os.geteuid())
        self.assertTrue(os.statvfs(root).f_flag & os.ST_RDONLY)
        # 管理者が用意した新しい合成fixtureだけを使う。実workspaceを指定しない。
        self.assertEqual(sorted(p.name for p in (root / 'task').iterdir()), ['sample.txt'])
        result = ManagedProcess(enabled=True, timeout=7).run({
            'action': 'COLLECT', 'root': str(root), 'owner_uid': os.geteuid(),
            'parent_pid': os.getpid(),
            'target': {'team_id': 1, 'project_id': 1, 'task_id': 1,
                       'student_id': 1, 'folder_path': 'task'},
        })
        self.assertEqual(set(result), {'files'})
        # RPCのfilesはpath/mode/dataを持つリスト。本文は画面・診断へ出さない。
        self.assertEqual({row['path'] for row in result['files']}, {'sample.txt'})
        self.assertTrue(all(row['mode'] == '100644' for row in result['files']))


@unittest.skipUnless(sys.platform == 'linux' and
                     os.environ.get('STAGE10_SYNTHETIC_NATIVE') == 'approved' and
                     os.environ.get('STAGE11_WORKSPACE_TEST_PARENT'),
                     'Requires approved isolated Linux workspace fixture')
class NativeWorkspaceComparisonTests(unittest.TestCase):
    def test_sandbox_comparison_accepts_unchanged_and_rejects_modified(self):
        from dataclasses import asdict
        from app.managed_process import ManagedProcess
        from app.submission_scope import SubmissionTarget
        from app.workspace_files import LinuxWorkspaces

        parent = Path(os.environ['STAGE11_WORKSPACE_TEST_PARENT'])
        self.assertTrue(parent.is_absolute() and not parent.is_symlink())
        self.assertEqual(parent.stat().st_uid, os.geteuid())
        with tempfile.TemporaryDirectory(prefix='workspace-check-', dir=parent) as root:
            target = SubmissionTarget(1, 1, 1, 1, 'task')
            adapter = LinuxWorkspaces(root, os.geteuid(), os.getegid(), member_id=1, project_id=1)
            proof = adapter.initialize_from_snapshot(
                target, 'a' * 40, str(uuid4()), {'task/sample.txt': ('100644', b'fixture\n')})
            job = {'action': 'UNCHANGED', 'root': root, 'owner_uid': os.geteuid(),
                   'owner_gid': os.getegid(), 'target': asdict(target), 'parent_pid': os.getpid(),
                   'basis_id': proof.basis_id, 'base_commit': proof.base_commit,
                   'files': None, 'proof': asdict(proof)}
            self.assertEqual(ManagedProcess(enabled=True, timeout=7).run(job), {'unchanged': True})
            (Path(root) / ('w-' + proof.workspace_id) / 'task' / 'sample.txt').write_bytes(b'changed\n')
            self.assertEqual(ManagedProcess(enabled=True, timeout=7).run(job), {'unchanged': False})
