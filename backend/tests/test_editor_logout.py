"""本人のlogoutを製品API・編集Cookie認可・合成DBへ接続して検証する。"""
from datetime import datetime, timedelta
from unittest.mock import patch
import unittest
from sqlalchemy.exc import SQLAlchemyError
import test_work_environment as fixtures
from app import models


class EditorLogoutTests(unittest.TestCase):
    setUpClass=fixtures.EnvironmentTests.__dict__['setUpClass']
    tearDownClass=fixtures.EnvironmentTests.__dict__['tearDownClass']
    setUp=fixtures.EnvironmentTests.setUp
    tearDown=fixtures.EnvironmentTests.tearDown
    headers=staticmethod(fixtures.EnvironmentTests.headers)
    decode_token=staticmethod(fixtures.EnvironmentTests.decode_token)
    register=fixtures.EnvironmentTests.register
    capture=fixtures.EnvironmentTests.capture
    start=fixtures.EnvironmentTests.start
    request=fixtures.EnvironmentTests.request
    open_session=fixtures.EnvironmentTests.open_session

    def active_cookie(self):
        basis=self.start();sid=self.open_session(basis)
        result=self.request('POST','/'+basis.id+'/editor-access',{'session_id':sid})
        self.assertEqual(result.status_code,200)
        name='work_editor_'+basis.workspace_id
        headers={'Cookie':name+'='+result.cookies[name]}
        self.assertEqual(self.client.get('/api/editor-gateway/'+basis.workspace_id,headers=headers).status_code,204)
        return basis,sid,headers

    def logout(self,uid='member',body=None):
        return self.client.post('/api/editor-sessions/logout',json={} if body is None else body,headers=self.headers(uid))

    def test_logout_rejects_still_unexpired_editor_cookie(self):
        basis,sid,headers=self.active_cookie()
        response=self.logout()
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{'state':'REVOKED'})
        self.db.expire_all();row=self.db.get(models.WorkEditingSession,sid)
        self.assertIsNotNone(row.revoked_at)
        self.assertGreater(row.expires_at,datetime.utcnow())
        self.assertNotEqual(self.client.get('/api/editor-gateway/'+basis.workspace_id,headers=headers).status_code,204)
        self.assertEqual(self.db.get(models.WorkBasis,basis.id).state,'ACTIVE')

    def test_other_user_logout_does_not_revoke_member(self):
        basis,sid,headers=self.active_cookie()
        self.assertEqual(self.logout('owner').status_code,200)
        self.assertIsNone(self.db.get(models.WorkEditingSession,sid).revoked_at)
        self.assertEqual(self.client.get('/api/editor-gateway/'+basis.workspace_id,headers=headers).status_code,204)

    def test_all_active_sessions_for_same_user_are_revoked_without_rewriting_expired_history(self):
        basis,first,_=self.active_cookie();second=self.open_session(basis)
        expired=self.open_session(basis)
        self.db.get(models.WorkEditingSession,expired).expires_at=datetime.utcnow()-timedelta(seconds=1)
        self.db.commit()
        self.assertEqual(self.logout().status_code,200)
        self.db.expire_all()
        self.assertIsNotNone(self.db.get(models.WorkEditingSession,first).revoked_at)
        self.assertIsNotNone(self.db.get(models.WorkEditingSession,second).revoked_at)
        self.assertIsNone(self.db.get(models.WorkEditingSession,expired).revoked_at)
        self.assertEqual(self.db.query(models.WorkEditingSession).count(),3)

    def test_missing_auth_is_rejected(self):
        self.assertIn(self.client.post('/api/editor-sessions/logout',json={}).status_code,(401,403))

    def test_body_cannot_choose_another_user(self):
        basis,sid,_=self.active_cookie()
        self.assertEqual(self.logout(body={'member_id':self.owner.id}).status_code,422)
        self.assertIsNone(self.db.get(models.WorkEditingSession,sid).revoked_at)

    def test_repeated_logout_keeps_evidence(self):
        basis,sid,_=self.active_cookie()
        before=self.git.read_ref(('heads','main'))
        self.assertEqual(self.logout().status_code,200)
        stamp=self.db.get(models.WorkEditingSession,sid,populate_existing=True).revoked_at
        self.assertEqual(self.logout().status_code,200)
        self.assertEqual(self.db.get(models.WorkEditingSession,sid,populate_existing=True).revoked_at,stamp)
        self.assertEqual(self.git.read_ref(('heads','main')),before)
        self.assertEqual(self.db.query(models.WorkEditingSession).count(),1)
        self.assertEqual(self.db.query(models.WorkBasis).count(),1)

    def test_commit_failure_is_not_success(self):
        basis,sid,_=self.active_cookie()
        with patch.object(self.db,'commit',side_effect=SQLAlchemyError('synthetic failure')):
            self.assertEqual(self.logout().status_code,503)
        self.assertIsNone(self.db.get(models.WorkEditingSession,sid,populate_existing=True).revoked_at)

    def test_commit_response_lost_does_not_unrevoke(self):
        basis,sid,_=self.active_cookie();commit=self.db.commit
        def lost():
            commit()
            raise SQLAlchemyError('synthetic response lost after commit')
        with patch.object(self.db,'commit',side_effect=lost):
            self.assertEqual(self.logout().status_code,503)
        self.assertIsNotNone(self.db.get(models.WorkEditingSession,sid,populate_existing=True).revoked_at)
        self.assertEqual(self.logout().status_code,200)
