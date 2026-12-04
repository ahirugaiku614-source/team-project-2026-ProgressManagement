"""製品の編集セッション・現在認可と合成ログイン台帳を接続して検証する。"""
from pathlib import Path
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import text
from app import models
from app.submission_scope import SubmissionTarget
from app.submission_provider import ProviderUnavailable
from app.synthetic_auth import SyntheticAuth,SyntheticAuthDenied,password_record
from app.synthetic_application import bound_sessions
from test_synthetic_auth import guard
import test_work_environment as fixtures
import test_task_review_api as review_fixtures
from app.task_review_api import get_review_sessions


class BoundSessionTests(unittest.TestCase):
    setUpClass=fixtures.EnvironmentTests.__dict__['setUpClass']
    tearDownClass=fixtures.EnvironmentTests.__dict__['tearDownClass']
    tearDown=fixtures.EnvironmentTests.tearDown
    headers=staticmethod(fixtures.EnvironmentTests.headers)
    decode_token=staticmethod(fixtures.EnvironmentTests.decode_token)
    register=fixtures.EnvironmentTests.register
    start=fixtures.EnvironmentTests.start
    request=fixtures.EnvironmentTests.request

    def setUp(self):
        fixtures.EnvironmentTests.setUp(self)
        self.basis=self.start()
        self.member.firebase_uid='stage10-synthetic-a';self.member.email='a@example.com';self.db.commit()
        accounts={label:{'firebase_uid':'stage10-synthetic-'+label.lower(),'email':label.lower()+'@example.com',
            'name':'合成'+label,**password_record('synthetic-session-'+label+'-password-123')} for label in ('A','B')}
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.auth=SyntheticAuth.provision(Path(self.directory.name)/'auth.sqlite',accounts,guard=guard)
        self.token=self.auth.login('A','synthetic-session-A-password-123')['token']
        self.sessions=bound_sessions(self.db,self.auth,self.auth.digest(self.token))
        b=self.basis
        self.target=SubmissionTarget(b.team_id,b.project_id,b.task_id,b.member_id,b.folder_path)

    def open(self):return self.sessions.open(self.member,self.basis)['session_id']

    def test_product_session_is_bound(self):
        sid=self.open();evidence=self.sessions.verify(self.target,sid,self.basis.source_generation)
        self.assertEqual(evidence.session_id,sid)
        self.assertEqual(evidence.workspace_id,self.basis.workspace_id)
        gated=self.sessions.verify_workspace(self.basis.workspace_id,sid)
        self.assertEqual(gated.session_id,sid)
        self.assertEqual(gated.workspace_id,self.basis.workspace_id)

    def test_logout_invalidates_cookie_gate_verifier(self):
        sid=self.open();self.auth.revoke(self.token)
        with self.assertRaises(ProviderUnavailable):bound_sessions(self.db,self.auth).verify(self.target,sid,self.basis.source_generation)

    def test_logout_invalidates_workspace_gate_verifier(self):
        sid=self.open();self.auth.revoke(self.token)
        with self.assertRaises(ProviderUnavailable):
            self.sessions.verify_workspace(self.basis.workspace_id,sid)

    def test_workspace_gate_reuses_actor_from_capability_query(self):
        sid=self.open()
        records=(self.db.get(models.WorkEditingSession,sid),
                 self.db.get(models.WorkBasis,self.basis.id),self.member)
        original_get=self.db.get
        user_reads=0
        def reject_user_reload(entity,identity,*args,**kwargs):
            nonlocal user_reads
            if entity is models.User:user_reads+=1
            return original_get(entity,identity,*args,**kwargs)
        with patch.object(self.db,'get',side_effect=reject_user_reload):
            evidence=self.sessions.verify_workspace(self.basis.workspace_id,sid,records=records)
        self.assertEqual(user_reads,1)
        self.assertEqual(evidence.session_id,sid)

    def test_workspace_gate_rejects_another_workspace(self):
        sid=self.open()
        with self.assertRaises(ProviderUnavailable):
            self.sessions.verify_workspace(str(uuid4()),sid)

    def test_workspace_gate_fails_closed_when_binding_lookup_fails(self):
        sid=self.open()
        with patch.object(self.auth,'verify_binding',side_effect=SyntheticAuthDenied()):
            with self.assertRaises(ProviderUnavailable):
                self.sessions.verify_workspace(self.basis.workspace_id,sid)

    def test_wrong_login_cannot_open(self):
        token=self.auth.login('B','synthetic-session-B-password-123')['token']
        with self.assertRaises(ProviderUnavailable):bound_sessions(self.db,self.auth,self.auth.digest(token)).open(self.member,self.basis)

    def test_db_revocation_still_checked(self):
        sid=self.open();self.db.get(models.WorkEditingSession,sid).revoked_at=__import__('datetime').datetime.utcnow();self.db.commit()
        with self.assertRaises(ProviderUnavailable):self.sessions.verify(self.target,sid,self.basis.source_generation)

    def test_unbound_session_is_not_authenticated(self):
        from app.work_environment import SnapshotEditingSessions
        sid=SnapshotEditingSessions(self.db).open(self.member,self.basis)['session_id']
        with self.assertRaises(ProviderUnavailable):self.sessions.verify(self.target,sid,self.basis.source_generation)


class SnapshotResumeAPITests(unittest.TestCase):
    setUpClass=review_fixtures.ReviewAPITests.__dict__['setUpClass']
    tearDownClass=review_fixtures.ReviewAPITests.__dict__['tearDownClass']
    tearDown=review_fixtures.ReviewAPITests.tearDown
    headers=staticmethod(review_fixtures.ReviewAPITests.headers)
    decode_token=staticmethod(review_fixtures.ReviewAPITests.decode_token)
    register=review_fixtures.ReviewAPITests.register
    capture=review_fixtures.ReviewAPITests.capture
    start=review_fixtures.ReviewAPITests.start
    request=review_fixtures.ReviewAPITests.request
    prepared=review_fixtures.ReviewAPITests.prepared

    def setUp(self):
        review_fixtures.ReviewAPITests.setUp(self)
        self.member.firebase_uid='stage10-synthetic-a';self.member.email='a@example.com';self.db.commit()
        self.basis,self.source,self.payload=self.prepared()
        accounts={label:{'firebase_uid':'stage10-synthetic-'+label.lower(),'email':label.lower()+'@example.com',
            'name':'synthetic '+label,**password_record('synthetic-session-'+label+'-password-123')} for label in ('A','B')}
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.now=int(time.time())
        self.clock=self.now-1800
        self.auth=SyntheticAuth.provision(Path(self.directory.name)/'auth.sqlite',accounts,guard=guard,clock=lambda:self.clock)
        self.old_token=self.auth.login('A','synthetic-session-A-password-123')['token']
        self.auth.bind(self.source.editing_session_id,self.auth.digest(self.old_token),self.member.firebase_uid)
        self.source.created_at=datetime.utcfromtimestamp(self.now-1500)
        self.source.submitted_at=datetime.utcfromtimestamp(self.now-1490)
        self.db.add(models.WorkEditingSession(id=self.source.editing_session_id,basis_id=self.basis.id,
            member_id=self.member.id,capture_policy='SAVED_SNAPSHOT_V1',
            expires_at=datetime.utcfromtimestamp(self.now-1200)))
        self.db.commit()
        self.clock=self.now
        self.token=self.auth.login('A','synthetic-session-A-password-123')['token']
        self.sessions=bound_sessions(self.db,self.auth,self.auth.digest(self.token))
        self.new_session=self.sessions.open(self.member,self.basis)['session_id']
        self.main.app.dependency_overrides[get_review_sessions]=lambda:self.sessions
        self.payload['editing_session_id']=self.new_session

    def call(self,action,payload=None,uid='stage10-synthetic-a'):
        return self.request('POST','/'+self.basis.id+'/'+action,payload or self.payload,uid=uid)

    def test_expired_capture_can_be_previewed_and_submitted_without_recapture(self):
        old_session=self.source.editing_session_id
        old_commit=self.source.commit_id
        result=self.call('preview')
        self.assertEqual(result.status_code,200,result.json())
        self.assertEqual(self.db.query(models.ChangeRequest).count(),0)
        submitted=self.call('change-request',{**self.payload,'confirmation_id':result.json()['confirmation_id']})
        self.assertEqual(submitted.status_code,200,submitted.json())
        self.assertEqual(submitted.json()['conversion_state'],'READY')
        self.db.refresh(self.source)
        self.assertEqual((self.source.editing_session_id,self.source.commit_id),(old_session,old_commit))
        self.assertEqual(self.db.query(models.WorkCaptureBinding).count(),1)

    def test_other_user_and_other_login_are_rejected(self):
        self.assertIn(self.call('preview',uid='owner').status_code,(403,404))
        token=self.auth.login('B','synthetic-session-B-password-123')['token']
        self.sessions=bound_sessions(self.db,self.auth,self.auth.digest(token))
        self.assertEqual(self.call('preview').status_code,503)

    def test_other_basis_session_is_rejected(self):
        other=self.start()
        sid=self.sessions.open(self.member,other)['session_id']
        self.assertEqual(self.call('preview',{**self.payload,'editing_session_id':sid}).status_code,503)

    def test_reassignment_and_membership_removal_are_rejected(self):
        self.task.assignee_id=self.owner.id;self.db.commit()
        self.assertIn(self.call('preview').status_code,(403,404,409))
        self.task.assignee_id=self.member.id;self.db.commit()
        self.assertNotEqual(self.call('preview').status_code,200)
        member=self.db.query(models.TeamMember).filter_by(team_id=self.team.id,user_id=self.member.id).one()
        self.db.delete(member);self.db.commit()
        self.assertIn(self.call('preview').status_code,(403,404))

    def test_removed_membership_and_changed_generation_are_rejected(self):
        member=self.db.query(models.TeamMember).filter_by(team_id=self.team.id,user_id=self.member.id).one()
        self.db.delete(member);self.db.commit()
        self.assertIn(self.call('preview').status_code,(403,404))

    def test_changed_workspace_generation_is_rejected(self):
        revision=self.db.get(models.WorkWorkspaceRevision,self.basis.workspace_id)
        revision.generation+=1;self.db.commit()
        self.assertNotEqual(self.call('preview').status_code,200)

    def test_expired_and_explicitly_revoked_editor_is_rejected(self):
        old=self.db.get(models.WorkEditingSession,self.source.editing_session_id)
        old.revoked_at=datetime.utcnow();self.db.commit()
        self.assertEqual(self.call('preview').status_code,503)

    def test_expired_and_explicitly_revoked_old_login_is_rejected(self):
        self.clock=self.now-1600
        self.auth.revoke(self.old_token)
        self.clock=self.now
        self.assertEqual(self.call('preview').status_code,503)

    def test_missing_old_binding_and_unexpired_old_session_are_rejected(self):
        old=self.db.get(models.WorkEditingSession,self.source.editing_session_id)
        old.expires_at=datetime.utcnow()+timedelta(minutes=1);self.db.commit()
        self.assertEqual(self.call('preview').status_code,503)
        old.expires_at=datetime.utcfromtimestamp(self.now-1200);self.db.commit()
        with self.auth.connection() as db:
            db.execute('DELETE FROM bindings WHERE editing_id=?',(old.id,));db.commit()
        self.assertEqual(self.call('preview').status_code,503)

    def test_snapshot_evidence_mismatch_is_rejected(self):
        self.source.file_count+=1;self.db.commit()
        self.assertNotEqual(self.call('preview').status_code,200)
        self.assertEqual(self.db.query(models.WorkReviewPreview).count(),0)

    def test_new_session_and_login_are_rechecked_at_submission(self):
        preview=self.call('preview');self.assertEqual(preview.status_code,200,preview.json())
        self.auth.revoke(self.token)
        result=self.call('change-request',{**self.payload,'confirmation_id':preview.json()['confirmation_id']})
        self.assertEqual(result.status_code,503)
        self.assertEqual(self.db.query(models.ChangeRequest).count(),0)

    def test_old_session_revoked_after_preview_is_rejected_at_submission(self):
        preview=self.call('preview');self.assertEqual(preview.status_code,200,preview.json())
        old=self.db.get(models.WorkEditingSession,self.source.editing_session_id)
        old.revoked_at=datetime.utcnow();self.db.commit()
        result=self.call('change-request',{**self.payload,'confirmation_id':preview.json()['confirmation_id']})
        self.assertEqual(result.status_code,503)
        self.assertEqual(self.db.query(models.ChangeRequest).count(),0)

    def test_new_session_is_rechecked_before_preview_commit(self):
        original=self.service._plan
        def expire_session(*args):
            recipe=original(*args)
            session=self.db.get(models.WorkEditingSession,self.new_session)
            session.expires_at=datetime.utcnow()-timedelta(seconds=1)
            self.db.flush()
            return recipe
        with patch.object(self.service,'_plan',side_effect=expire_session):
            result=self.call('preview')
        self.assertEqual(result.status_code,503)
        self.assertEqual(self.db.query(models.WorkReviewPreview).count(),0)

    def test_postgres_revocation_waits_for_preview_and_blocks_next_preview(self):
        if self.engine.dialect.name!='postgresql':self.skipTest('PostgreSQL required')
        entered,release,writer_ready=Event(),Event(),Event()
        original=self.service._plan
        old_id=self.source.editing_session_id
        writer_pid=[]

        def hold_plan(*args):
            recipe=original(*args)
            entered.set()
            if not release.wait(10):raise RuntimeError('preview test timed out')
            return recipe

        def revoke():
            with self.engine.begin() as connection:
                writer_pid.append(connection.execute(text('SELECT pg_backend_pid()')).scalar_one())
                writer_ready.set()
                connection.execute(text('UPDATE work_editing_sessions SET revoked_at=now() WHERE id=:id'),
                                   {'id':old_id})

        with patch.object(self.service,'_plan',side_effect=hold_plan), ThreadPoolExecutor(max_workers=2) as pool:
            preview=pool.submit(self.call,'preview')
            try:
                self.assertTrue(entered.wait(10))
                writer=pool.submit(revoke)
                self.assertTrue(writer_ready.wait(10))
                blocked=False
                deadline=time.monotonic()+5
                with self.engine.connect() as observer:
                    while time.monotonic()<deadline:
                        blocked=bool(observer.execute(text('SELECT pg_blocking_pids(:pid)'),
                                                      {'pid':writer_pid[0]}).scalar_one())
                        if blocked:break
                        time.sleep(0.05)
                self.assertTrue(blocked,'revocation did not wait for the preview transaction')
            finally:
                release.set()
            self.assertEqual(preview.result(timeout=15).status_code,200)
            writer.result(timeout=15)
        self.db.expire_all()
        self.assertEqual(self.call('preview').status_code,503)
        self.assertEqual(self.db.query(models.WorkReviewPreview).count(),1)


if __name__=='__main__':unittest.main()
