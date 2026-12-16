import unittest

from app.saved_work_handoff import HandoffConflict, plan_handoff


class SavedWorkHandoffTests(unittest.TestCase):
    def test_initial_handoff_files_are_not_a_clean_baseline(self):
        from app.workspace_files import manifest_digest, matches_baseline
        shared = {'task/main': ['100644', 'a' * 64]}
        carried = {**shared, 'task/index.html': ['100644', 'b' * 64]}
        record = {'files': carried, 'baseline_digest': manifest_digest(shared)}
        self.assertFalse(matches_baseline(record, carried))
        self.assertTrue(matches_baseline(record, shared))
        self.assertTrue(matches_baseline({'files': shared}, shared))
        self.assertFalse(matches_baseline({'files': shared}, carried))

    def test_only_saved_delta_survives_new_shared_head(self):
        base = {'a': b'1', 'b': b'2', 'c': b'3'}
        saved = {**base, 'index.html': b'local'}
        head = {'a': b'new', 'c': b'3', 'other': b'team'}
        result = plan_handoff(base, saved, head)
        self.assertEqual(result, {**head, 'index.html': b'local'})
        self.assertNotIn('index.html', head)
        self.assertEqual(saved, {**base, 'index.html': b'local'})

    def test_same_change_is_idempotent_and_divergence_blocks(self):
        base, saved = {'a': b'1'}, {'a': b'2'}
        self.assertEqual(plan_handoff(base, saved, saved), saved)
        for head in ({}, {'a': b'3'}):
            with self.assertRaises(HandoffConflict):
                plan_handoff(base, saved, head)

    def test_deletion_requires_evidence_and_no_shared_edit(self):
        base = {'a': b'1'}
        with self.assertRaises(HandoffConflict):
            plan_handoff(base, {}, base)
        with self.assertRaises(HandoffConflict):
            plan_handoff(base, {}, {'a': b'2'}, deletions=['a'])
        self.assertEqual(plan_handoff(base, {}, base, deletions=['a']), {})

    def test_file_directory_conflict_blocks(self):
        with self.assertRaises(HandoffConflict):
            plan_handoff({}, {'a/b': b'local'}, {'a': b'team'})

    def test_isolated_git_preserves_other_tasks_and_requires_ancestor(self):
        from tempfile import TemporaryDirectory
        from test_task_review import ReviewFixture
        from app.saved_work_handoff import plan_workspace
        from app.review_git import ReviewInvalid

        with TemporaryDirectory() as directory:
            git = ReviewFixture(directory)
            files = {p: ('100644', p.encode()) for p in ('a', 'b', 'c')}
            base = {'task/' + p: v for p, v in files.items()}
            first = git.run('commit-tree', git.tree(base), data=b'first').decode().strip()
            shared = {**base, 'task/a': ('100644', b'new'), 'other/x': ('100644', b'other')}
            head = git.run('commit-tree', git.tree(shared), '-p', first, data=b'next').decode().strip()
            git.run('update-ref', 'refs/heads/main', head)
            saved = {**files, 'index.html': ('100644', b'local')}
            result = plan_workspace(git, 'task', first, head, saved)
            self.assertEqual(result, {**shared, 'task/index.html': saved['index.html']})
            with self.assertRaises(HandoffConflict):
                plan_workspace(git, 'task', first, first, saved)
            with self.assertRaises(ReviewInvalid):
                plan_workspace(git, 'task', first, head, {'../other/x': saved['index.html']})
            git.run('update-ref', 'refs/heads/main', first, head)
            with self.assertRaises(HandoffConflict):
                plan_workspace(git, 'task', head, first, saved)
