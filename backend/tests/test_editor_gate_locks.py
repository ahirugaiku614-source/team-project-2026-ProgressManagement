"""読取りgateだけの共有ロックと、書込みAPIの既存排他ロックを実APIで検証する。"""
import copy
from datetime import datetime
from unittest.mock import patch
from sqlalchemy import event
from app import models
from app.submissions import lock_target,lock_target_readonly
from app.task_review_api import get_gateway_environment
from app.work_environment import WorkEnvironment
import test_work_environment as fixtures


class GateReadLocksTests(fixtures.EnvironmentTests):
    def test_normal_entry_keeps_shared_native_routes_unchanged(self):
        # 同一processで通常入口を先にimportした実際の順序を使う。
        # 旧Editorの認可をmockで通すのでなく、合成入口にはroute自体がないことを確認。
        from app import application_routes
        self.assertIsNot(self.main.app,application_routes.app)
        legacy='/api/teams/{team_id}/projects/{project_id}/editor'
        # FastAPIの遅延includeも含む実公開契約で確認し、内部routerの型に依存しない。
        self.assertIn(legacy,self.main.app.openapi()['paths'])
        self.assertNotIn(legacy,application_routes.app.openapi()['paths'])

    def readonly_gate(self):
        selected=copy.copy(self.runtime.sessions)
        selected.target_locker=lock_target_readonly
        self.main.app.dependency_overrides[get_gateway_environment]=lambda:WorkEnvironment(self.service,selected,editor_gateway=True)
        self.addCleanup(self.main.app.dependency_overrides.pop,get_gateway_environment,None)

    def modes(self):
        modes=[]
        def observe(state):
            arg=getattr(state.statement,'_for_update_arg',None)
            if arg is not None:modes.append(arg.read)
        event.listen(self.db,'do_orm_execute',observe)
        self.addCleanup(event.remove,self.db,'do_orm_execute',observe)
        return modes

    def test_read_gate_uses_one_complete_shared_authorization_pass(self):
        b=self.start();sid=self.open_session(b)
        r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        self.readonly_gate();modes=self.modes()
        sql_count=[0]
        def count_sql(*args):sql_count[0]+=1
        engine=self.db.get_bind()
        event.listen(engine,'before_cursor_execute',count_sql)
        try:
            cookie=r.headers['set-cookie'].split(';')[0]
            with self.assertLogs('app.task_review_api',level='DEBUG') as timing:
                gate=self.client.get('/api/editor-gateway/'+b.workspace_id,headers={'Cookie':cookie})
        finally:
            event.remove(engine,'before_cursor_execute',count_sql)
        self.assertEqual(gate.status_code,204)
        self.assertIn('outcome=authorized',timing.output[0])
        self.assertIn('workspace_authorization_ms=',timing.output[0])
        self.assertNotIn(b.workspace_id,timing.output[0])
        self.assertNotIn(cookie,timing.output[0])
        # 4表すべてのロックを一度ずつ保持し、gateのDB往復を抑える。
        self.assertEqual(len(modes),4)
        self.assertTrue(all(modes))
        self.assertLessEqual(sql_count[0],6)

    def test_read_gate_rejects_cookie_for_another_workspace(self):
        b=self.start();sid=self.open_session(b)
        r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        self.readonly_gate()
        gate=self.client.get('/api/editor-gateway/22222222-2222-4222-8222-222222222222',
            headers={'Cookie':r.headers['set-cookie'].split(';')[0]})
        self.assertNotEqual(gate.status_code,204)

    def test_writing_api_keeps_exclusive_even_when_gate_is_configured(self):
        b=self.start();sid=self.open_session(b);self.readonly_gate();modes=self.modes()
        r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        self.assertEqual(r.status_code,200);self.assertTrue(modes);self.assertFalse(any(modes))
        self.assertIs(self.runtime.sessions.target_locker,lock_target)

    def test_current_basis_uses_shared_locks_and_releases_transaction(self):
        b=self.start();basis_id=b.id;modes=self.modes()
        with patch.object(self.db,'rollback',wraps=self.db.rollback) as rollback:
            response=self.request('GET','/current')
            rollback.assert_called_once()
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['basis']['id'],basis_id)
        self.assertEqual(len(modes),4)
        self.assertTrue(all(modes))

    def test_current_basis_still_rejects_another_member(self):
        self.start()
        response=self.request('GET','/current',uid='owner')
        self.assertEqual(response.status_code,403)

    def test_revoked_session_is_still_denied_by_read_gate(self):
        b=self.start();sid=self.open_session(b)
        r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        self.readonly_gate();self.db.get(models.WorkEditingSession,sid).revoked_at=datetime.utcnow();self.db.commit()
        gate=self.client.get('/api/editor-gateway/'+b.workspace_id,headers={'Cookie':r.headers['set-cookie'].split(';')[0]})
        self.assertNotEqual(gate.status_code,204)

    def test_assignee_change_is_still_denied_by_read_gate(self):
        b=self.start();sid=self.open_session(b)
        r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        self.readonly_gate();self.db.get(models.Task,b.task_id).assignee_id=self.owner.id;self.db.commit()
        gate=self.client.get('/api/editor-gateway/'+b.workspace_id,headers={'Cookie':r.headers['set-cookie'].split(';')[0]})
        self.assertNotEqual(gate.status_code,204)
