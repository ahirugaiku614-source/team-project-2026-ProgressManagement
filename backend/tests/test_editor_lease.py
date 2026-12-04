"""認可付き接続更新と既存WebSocketの短命権限を合成DB・実APIで確認する。"""
from datetime import datetime, timedelta
import unittest
from app import models
from app.submissions import token_digest
import test_work_environment as fixtures


class EditorLeaseTests(fixtures.EnvironmentTests):
    def access(self, basis, sid):
        return self.request('POST', '/' + basis.id + '/editor-access', {'session_id': sid})

    def test_active_socket_lease_renews_but_expired_lease_does_not(self):
        b=self.start();sid=self.open_session(b)
        first=self.access(b,sid);name='work_editor_'+b.workspace_id
        original=self.db.get(models.WorkEditorAccess,token_digest(first.cookies[name]))
        original.expires_at=datetime.utcnow()+timedelta(seconds=10)
        expired=models.WorkEditorAccess(token_digest='f'*64,session_id=sid,workspace_id=b.workspace_id,
            expires_at=datetime.utcnow()-timedelta(seconds=1))
        self.db.add(expired);self.db.commit();expired_at=expired.expires_at
        response=self.access(b,sid)
        self.assertEqual(response.status_code,200)
        self.db.refresh(original);self.db.refresh(expired)
        self.assertGreater(original.expires_at,datetime.utcnow()+timedelta(seconds=40))
        self.assertEqual(expired.expires_at,expired_at)
        # 既存WebSocketが保持する古い値でも認可gateを通る。有効期限切れは復活しない。
        for token,expected in [(first.cookies[name],204),('invalid',401)]:
            r=self.client.get('/api/editor-gateway/'+b.workspace_id,headers={'Cookie':name+'='+token})
            self.assertEqual(r.status_code,expected)
        self.assertEqual(self.db.query(models.TaskSubmission).count(),0)
        self.assertEqual(self.db.query(models.ChangeRequest).count(),0)

    def test_update_does_not_touch_another_editing_session(self):
        b=self.start();one=self.open_session(b);two=self.open_session(b)
        first=self.access(b,one);name='work_editor_'+b.workspace_id
        row=self.db.get(models.WorkEditorAccess,token_digest(first.cookies[name]))
        row.expires_at=datetime.utcnow()+timedelta(seconds=10);self.db.commit();before=row.expires_at
        self.assertEqual(self.access(b,two).status_code,200)
        self.db.refresh(row);self.assertEqual(row.expires_at,before)

    def test_update_is_bounded_by_session_expiry(self):
        b=self.start();sid=self.open_session(b);first=self.access(b,sid)
        session=self.db.get(models.WorkEditingSession,sid)
        session.expires_at=datetime.utcnow()+timedelta(seconds=30);self.db.commit()
        self.assertEqual(self.access(b,sid).status_code,200)
        rows=self.db.query(models.WorkEditorAccess).filter_by(session_id=sid).all()
        self.assertTrue(all(row.expires_at<=session.expires_at for row in rows))

    def test_revoked_session_cannot_renew_existing_lease(self):
        b=self.start();sid=self.open_session(b);first=self.access(b,sid)
        row=self.db.get(models.WorkEditorAccess,token_digest(first.cookies['work_editor_'+b.workspace_id]))
        before=row.expires_at
        self.db.get(models.WorkEditingSession,sid).revoked_at=datetime.utcnow();self.db.commit()
        self.assertNotEqual(self.access(b,sid).status_code,200)
        self.db.refresh(row);self.assertEqual(row.expires_at,before)
