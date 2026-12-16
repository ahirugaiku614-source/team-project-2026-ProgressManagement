"""Stage 9の合成API・セッション・新世代契約。実エディターの真正性は証明しない。"""
from dataclasses import replace
from datetime import datetime, timedelta
import sys
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_task_review_api as fixtures
from app import models
from app.task_review_api import get_work_environment, get_review_sessions
from app.work_environment import EditingSessions, EditorAttestation, WorkEnvironment
from app.submission_provider import ProviderUnavailable
from app.submission_scope import SubmissionTarget


class SyntheticAuthority:
    """管理側fixtureだけから状態を設定する。HTTPや拡張の自己申告とは接続しない。"""
    def __init__(self):self.saved=True;self.exclusive=True;self.replay=False
    def inspect(self, sid, basis, challenge):
        now = int(time.time())
        return EditorAttestation(sid, basis.id, basis.workspace_id, basis.source_generation,
            'old-challenge' if self.replay else challenge, now, now+20, self.saved, self.exclusive)


class EnvironmentTests(unittest.TestCase):
    setUpClass=fixtures.ReviewAPITests.__dict__['setUpClass']
    tearDownClass=fixtures.ReviewAPITests.__dict__['tearDownClass']
    tearDown=fixtures.ReviewAPITests.tearDown
    headers=staticmethod(fixtures.ReviewAPITests.headers)
    decode_token=staticmethod(fixtures.ReviewAPITests.decode_token)
    register=fixtures.ReviewAPITests.register
    capture=fixtures.ReviewAPITests.capture
    start=fixtures.ReviewAPITests.start
    request=fixtures.ReviewAPITests.request
    prepared=fixtures.ReviewAPITests.prepared
    preview=fixtures.ReviewAPITests.preview

    def setUp(self):
        fixtures.ReviewAPITests.setUp(self)
        self.authority=SyntheticAuthority()
        self.trusted_sessions=EditingSessions(self.db,self.authority)
        self.runtime=WorkEnvironment(self.service,self.trusted_sessions,editor_gateway=True)
        self.workspaces.unchanged=lambda basis:True
        self.main.app.dependency_overrides[get_work_environment]=lambda:self.runtime

    def open_session(self,basis):return self.request('POST','/'+basis.id+'/editing-sessions',{}).json()['session_id']

    def test_version_and_workspace_are_server_bound(self):
        b=self.start();r=self.request('GET','/'+b.id).json()
        self.assertEqual(r['base_version'],self.base);self.assertEqual(r['workspace_id'],b.workspace_id)

    def test_lost_collection_response_lookup_is_read_only(self):
        b,s,_=self.prepared();before=self.git.read_ref(('heads','main'));count=self.db.query(models.TaskSubmission).count()
        with patch.object(self.git,'journal_create',side_effect=AssertionError('GET must not write')):
            r=self.request('GET','/'+b.id+'/requests/'+s.request_id)
        self.assertEqual(r.status_code,200);self.assertEqual(r.json()['submission_id'],s.id)
        self.assertEqual(self.db.query(models.TaskSubmission).count(),count);self.assertEqual(self.git.read_ref(('heads','main')),before)

    def test_missing_request_is_unknown_not_not_executed(self):
        b=self.start();r=self.request('GET','/'+b.id+'/requests/'+str(uuid4())).json()
        self.assertEqual(r['outcome'],'UNKNOWN');self.assertIsNone(r['submission_id'])

    def test_other_member_cannot_lookup_request(self):
        b,s,_=self.prepared();self.assertEqual(self.request('GET','/'+b.id+'/requests/'+s.request_id,uid='owner').status_code,403)

    def test_request_cannot_cross_basis(self):
        b,s,_=self.prepared();other=self.start()
        self.assertEqual(self.request('GET','/'+other.id+'/requests/'+s.request_id).status_code,409)

    def test_confirmation_status_and_expiry_do_not_convert(self):
        b,s,p=self.prepared();v=self.preview(b,p);path='/'+b.id+'/confirmations/'+v['confirmation_id']
        self.assertEqual(self.request('GET',path).json()['state'],'AVAILABLE')
        self.db.get(models.WorkReviewPreview,v['confirmation_id']).expires_at=datetime.utcnow()-timedelta(seconds=1);self.db.commit()
        self.assertEqual(self.request('GET',path).json()['state'],'EXPIRED');self.assertEqual(self.db.query(models.ChangeRequest).count(),0)

    def test_confirmation_cannot_cross_basis(self):
        b,s,p=self.prepared();v=self.preview(b,p);other=self.start()
        self.assertEqual(self.request('GET','/'+other.id+'/confirmations/'+v['confirmation_id']).status_code,404)

    def test_deletion_evidence_is_scoped_and_contains_no_blob(self):
        b,s,p=self.prepared();r=self.request('GET','/'+b.id+'/deletion-intents?submission_id='+s.id)
        self.assertEqual(r.json(),{'intents':[]})

    def test_session_is_bound_and_revocable(self):
        b=self.start();sid=self.open_session(b);target=SubmissionTarget(b.team_id,b.project_id,b.task_id,b.member_id,b.folder_path)
        self.assertTrue(self.trusted_sessions.verify(target,sid,b.source_generation).saved)
        self.db.get(models.WorkEditingSession,sid).revoked_at=datetime.utcnow();self.db.commit()
        with self.assertRaises(ProviderUnavailable):self.trusted_sessions.verify(target,sid,b.source_generation)

    def test_session_replay_and_multiple_editors_are_rejected(self):
        b=self.start();sid=self.open_session(b);target=SubmissionTarget(b.team_id,b.project_id,b.task_id,b.member_id,b.folder_path)
        self.authority.replay=True
        with self.assertRaises(ProviderUnavailable):self.trusted_sessions.verify(target,sid,1)
        self.authority.replay=False;self.authority.exclusive=False
        with self.assertRaises(ProviderUnavailable):self.trusted_sessions.verify(target,sid,1)

    def test_default_authority_does_not_trust_session_id(self):
        b=self.start();sid=self.open_session(b);target=SubmissionTarget(b.team_id,b.project_id,b.task_id,b.member_id,b.folder_path)
        with self.assertRaises(ProviderUnavailable):EditingSessions(self.db).verify(target,sid,1)

    def test_environment_prepare_is_idempotent_and_keeps_main(self):
        key=str(uuid4());a=self.request('POST','/environment',{'request_id':key}).json()
        b=self.request('POST','/environment',{'request_id':key}).json()
        self.assertEqual(a,b);self.assertEqual(a['state'],'CONFIRMED');self.assertEqual(self.db.query(models.WorkBasis).count(),1)
        self.assertEqual(self.git.read_ref(('heads','main')),self.base)

    def test_environment_request_refuses_different_input(self):
        key=str(uuid4());self.request('POST','/environment',{'request_id':key})
        r=self.request('POST','/environment',{'request_id':key,'previous_basis_id':str(uuid4())})
        self.assertEqual(r.status_code,409)

    def test_latest_refuses_dirty_and_saved_unsubmitted_changes(self):
        b=self.start();sid=self.open_session(b);p={'request_id':str(uuid4()),'previous_basis_id':b.id,'session_id':sid}
        self.authority.saved=False
        self.assertEqual(self.request('POST','/environment',p).json()['detail']['code'],'UNSAVED_CHANGES')
        self.authority.saved=True;self.workspaces.unchanged=lambda basis:False
        self.assertEqual(self.request('POST','/environment',p).json()['detail']['code'],'UNSUBMITTED_CHANGES')
        self.assertEqual(self.db.query(models.WorkBasis).count(),1)

    def test_latest_uses_new_workspace_and_retains_old(self):
        b=self.start();sid=self.open_session(b);old_workspace=b.workspace_id
        r=self.request('POST','/environment',{'request_id':str(uuid4()),'previous_basis_id':b.id,'session_id':sid})
        self.assertEqual(r.status_code,200);new=self.db.get(models.WorkBasis,r.json()['basis_id'])
        self.assertNotEqual(new.workspace_id,old_workspace);self.assertEqual(self.db.get(models.WorkBasis,b.id).state,'SUPERSEDED')
        self.assertEqual(self.git.basis_ref(b.id),self.base)

    def test_unknown_prepare_retains_admission_and_does_not_retry(self):
        key=str(uuid4())
        with patch.object(self.service,'start',side_effect=RuntimeError('synthetic preparation failure')) as initialize:
            self.assertEqual(self.request('POST','/environment',{'request_id':key}).status_code,503)
            r=self.request('POST','/environment',{'request_id':key})
            self.assertEqual(r.json()['state'],'PROCESSING');self.assertEqual(initialize.call_count,1)

    def test_password_rotation_blocks_cookie_issuance_and_existing_lease(self):
        from app.editor_password_store import allocate, configure
        basis = self.start()
        sid = self.open_session(basis)
        access = '/' + basis.id + '/editor-access'
        result = self.request('POST', access, {'session_id': sid})
        name = 'work_editor_' + basis.workspace_id
        headers = {'Cookie': name + '=' + result.cookies[name]}
        key = bytes(range(32))
        configure(self.db, basis.member_id, 'synthetic test one', 0, 'initialize', key)
        allocate(self.db, basis.member_id, basis.workspace_id, basis.source_generation, str(uuid4()), key)
        configure(self.db, basis.member_id, 'synthetic test two', 1, 'reset', key)
        self.db.commit()
        for response in (self.request('POST', access, {'session_id': sid}),
                         self.client.get('/api/editor-gateway/' + basis.workspace_id, headers=headers)):
            self.assertEqual(response.status_code, 403)
            self.assertNotIn('set-cookie', response.headers)

    def test_access_cookie_is_short_lived_scoped_and_not_in_json(self):
        b=self.start();sid=self.open_session(b)
        r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        self.assertEqual(r.status_code,200);self.assertEqual(r.json()['url'],'/code-server/'+b.workspace_id+'/')
        cookie=r.headers['set-cookie'];self.assertIn('Secure',cookie);self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=strict',cookie)
        name='work_editor_'+b.workspace_id;token=r.cookies[name]
        self.assertNotIn(token,r.text);self.assertNotEqual(self.db.query(models.WorkEditorAccess).one().token_digest,token)
        headers={'Cookie':name+'='+token}
        self.assertEqual(self.client.get('/api/editor-gateway/'+b.workspace_id,headers=headers).status_code,204)
        self.assertEqual(self.client.get('/api/editor-gateway/'+str(uuid4()),headers=headers).status_code,401)

    def test_access_revocation_is_enforced_on_each_read(self):
        b=self.start();sid=self.open_session(b);r=self.request('POST','/'+b.id+'/editor-access',{'session_id':sid})
        name='work_editor_'+b.workspace_id;headers={'Cookie':name+'='+r.cookies[name]}
        self.db.get(models.WorkEditingSession,sid).revoked_at=datetime.utcnow();self.db.commit()
        self.assertEqual(self.client.get('/api/editor-gateway/'+b.workspace_id,headers=headers).status_code,503)
        authorized_request = {**headers, 'X-Editor-Auth-Request': '1'}
        response = self.client.get('/api/editor-gateway/'+b.workspace_id, headers=authorized_request)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['detail']['code'], 'AUTHENTICATION_REQUIRED')
        self.assertNotIn('set-cookie', response.headers)

    def test_editor_access_rejects_revoked_or_expired_session_without_issuing_access(self):
        basis = self.start()
        path = f'/{basis.id}/editor-access'
        for field in ('revoked_at', 'expires_at'):
            with self.subTest(field=field):
                sid = self.open_session(basis)
                session = self.db.get(models.WorkEditingSession, sid)
                setattr(session, field, datetime.utcnow() - timedelta(seconds=1))
                self.db.commit()
                count = self.db.query(models.WorkEditingSession).count()
                response = self.request('POST', path, {'session_id': sid})
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()['detail']['code'], 'AUTHENTICATION_REQUIRED')
                self.assertNotIn('set-cookie', response.headers)
                self.assertEqual(self.db.query(models.WorkEditingSession).count(), count)
                self.assertEqual(self.db.query(models.WorkEditorAccess).count(), 0)

    def test_editor_access_and_session_creation_reject_unauthenticated_or_unassigned_user(self):
        basis = self.start()
        sid = self.open_session(basis)
        for headers, expected in ((self.headers('invalid'), (401,)), ({}, (401, 403)),
                                  (self.headers('owner'), (403,))):
            with self.subTest(expected=expected):
                for endpoint, body in (('editor-access', {'session_id': sid}), ('editing-sessions', {})):
                    response = self.client.post(f'{self.url}/{basis.id}/{endpoint}', json=body, headers=headers)
                    self.assertIn(response.status_code, expected)
                    self.assertNotIn('set-cookie', response.headers)
        self.assertEqual(self.db.query(models.WorkEditingSession).count(), 1)
        self.assertEqual(self.db.query(models.WorkEditorAccess).count(), 0)

    def test_editor_access_separates_editing_authorization_from_verifier_failure(self):
        from app.submission_provider import EditorAuthorizationDenied

        basis = self.start()
        sid = self.open_session(basis)
        for error, status, code in (
            (EditorAuthorizationDenied('synthetic'), 403, 'REVIEW_FORBIDDEN'),
            (ProviderUnavailable('synthetic'), 503, 'REVIEW_SERVICE_UNAVAILABLE'),
        ):
            with self.subTest(status=status), patch.object(self.trusted_sessions, 'verify', side_effect=error):
                response = self.request('POST', f'/{basis.id}/editor-access', {'session_id': sid})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()['detail']['code'], code)
                self.assertNotIn('set-cookie', response.headers)
        self.assertEqual(self.db.query(models.WorkEditingSession).count(), 1)
        self.assertEqual(self.db.query(models.WorkEditorAccess).count(), 0)

    def test_default_runtime_rejects_prepare_and_access(self):
        from app.task_review import TaskReviewService
        denied=TaskReviewService(self.db,session_factory=self.git.session)
        self.main.app.dependency_overrides[get_work_environment]=lambda:WorkEnvironment(denied)
        self.assertFalse(self.request('GET','/environment').json()['prepare_enabled'])
        self.assertEqual(self.request('POST','/environment',{'request_id':str(uuid4())}).status_code,503)

    def test_unknown_environment_read_does_not_initialize(self):
        r=self.request('GET','/environment/requests/'+str(uuid4())).json()
        self.assertEqual(r['state'],'UNKNOWN');self.assertEqual(self.db.query(models.WorkBasis).count(),0)

    def test_old_start_cannot_bypass_durable_environment_admission(self):
        with patch.object(self.workspaces,'initialize_from_snapshot',create=True) as initialize:
            r=self.request('POST',payload={})
        self.assertEqual(r.status_code,409);self.assertEqual(r.json()['detail']['code'],'ENVIRONMENT_REQUEST_REQUIRED')
        initialize.assert_not_called();self.assertEqual(self.db.query(models.WorkBasis).count(),0)

    def test_review_context_reuses_existing_change_request(self):
        b,s,p=self.prepared();v=self.preview(b,p);p['confirmation_id']=v['confirmation_id']
        result=self.request('POST','/'+b.id+'/change-request',p).json()
        url=f'/api/teams/{self.team.id}/projects/{self.project.id}/change-requests/{result["change_request_id"]}/task-context'
        r=self.client.get(url,headers=self.headers('owner'))
        self.assertEqual(r.status_code,200);self.assertEqual(r.json()['task_id'],self.task.id)

    def test_expired_session_and_other_task_rejected(self):
        b=self.start();sid=self.open_session(b);target=SubmissionTarget(b.team_id,b.project_id,b.task_id,b.member_id,b.folder_path)
        with self.assertRaises(ProviderUnavailable):self.trusted_sessions.verify(replace(target,task_id=999),sid,1)
        self.db.get(models.WorkEditingSession,sid).expires_at=datetime.utcnow()-timedelta(seconds=1);self.db.commit()
        with self.assertRaises(ProviderUnavailable):self.trusted_sessions.verify(target,sid,1)

    def test_review_registration_ack_loss_preserves_confirmed_request(self):
        b,s,p=self.prepared();v=self.preview(b,p);original=self.db.commit;lost=[]
        def commit():
            original()
            converted=self.db.get(models.TaskReviewConversion,s.id)
            if converted is not None and converted.state=='READY' and not lost:
                lost.append(True);raise RuntimeError('synthetic commit acknowledgement loss')
        with patch.object(self.db,'commit',side_effect=commit):
            converted=self.service.convert(self.member,b.id,s.id,p['title'],confirmation_id=v['confirmation_id'])
        self.assertEqual(converted.state,'READY');self.assertEqual(self.db.query(models.ChangeRequest).count(),1)
        self.assertEqual(self.git.read_ref(('heads','main')),self.base)

    def test_two_members_collect_review_integrate_and_prepare_latest(self):
        b, new_main = self._integrated_workspace()
        from app.submission_targets import register_submission_target
        task=models.Task(title='合成メンバーBのタスク',user_id=self.owner.id,team_id=self.team.id,assignee_id=self.owner.id)
        self.db.add(task);self.db.commit()
        register_submission_target(self.db,self.owner,team_id=self.team.id,project_id=self.project.id,
            task_id=task.id,student_id=self.owner.id,folder_path='member-b')
        self.db.commit()
        other=self.service.start(self.owner,self.team.id,self.project.id,task.id)
        self.assertEqual(other.base_commit,new_main);self.assertNotEqual(other.workspace_id,b.workspace_id)
        self.assertEqual(self.git.basis_ref(b.id),self.base)

    def _integrated_workspace(self):
        # 認可・HMAC・DB・Git変換・レビュー・統合は製品処理。OS境界だけを
        # portable adapterへ置き換え、実Linuxで成功したとは扱わない。
        from pathlib import Path
        from app.submission_authorization import authorized_rpc_provider, CollectorAuthorizationVerifier
        from app.submission_rpc import RPCKeys, CollectorRPCServer, MemoryReplayLedger
        from app.submission_git import GitSnapshotStore
        from app.submission_provider import get_submission_provider
        from app.project_storage import get_project_storage
        from app.review_git import ReviewGit
        import app.change_request_integration as integration
        import stage9_git_adapter as portable
        b=self.start();sid=self.open_session(b)
        self.workspaces.sessions[sid]=(b.id,b.workspace_id,b.source_generation)
        self.main.app.dependency_overrides[get_review_sessions]=lambda:self.trusted_sessions
        target=SubmissionTarget(b.team_id,b.project_id,b.task_id,b.member_id,b.folder_path)
        keys=RPCKeys(b'synthetic-demo-request-key'*2,b'synthetic-demo-response-key'*2)
        key=b'synthetic-demo-authorization-key'*2;calls=[]
        def collect(target,session):calls.append(1);return {'main.txt':('100644',b'synthetic edited file\n')}
        verifier=CollectorAuthorizationVerifier(key,'collector-a',target,1,sessions=self.trusted_sessions)
        rpc=CollectorRPCServer(keys,MemoryReplayLedger(),{target:(1,collect)},verifier)
        class Transport:
            def exchange(self,frame,**kwargs):return rpc.handle(frame)
        provider=authorized_rpc_provider(self.db,self.member,rpc_keys=keys,authorization_key=key,
            collector_id='collector-a',target=target,generation=1,store=GitSnapshotStore(self.git.session),
            transport=Transport(),sessions=self.trusted_sessions,ledger=MemoryReplayLedger())
        self.main.app.dependency_overrides[get_submission_provider]=lambda:provider
        base=f'/api/teams/{self.team.id}/projects/{self.project.id}/tasks/{self.task.id}'
        permit=self.client.post(base+'/submission-permits',json={'editing_session_id':sid},headers=self.headers('member')).json()['permit']
        captured=self.request('POST','/'+b.id+'/collections',{'request_id':str(uuid4()),
            'editing_session_id':sid,'permit':permit,'has_unsaved_changes':False})
        self.assertEqual(captured.status_code,202)
        payload={'submission_id':captured.json()['submission_id'],'title':'合成メンバーAの変更'}
        view=self.preview(b,payload);payload['confirmation_id']=view['confirmation_id']
        submitted=self.request('POST','/'+b.id+'/change-request',payload)
        self.assertEqual(submitted.status_code,200);cr=submitted.json()['change_request_id']
        self.main.app.dependency_overrides[get_project_storage]=lambda:object()
        self.git.project=Path(self.temp.name)
        path=f'/api/teams/{self.team.id}/projects/{self.project.id}/change-requests/{cr}'
        with patch.object(ReviewGit,'session',side_effect=self.git.session), \
             patch.object(self.git,'new_directory',side_effect=portable.directory), \
             patch.object(integration,'IntegrationJournal',portable.PortableJournal), \
             patch.object(integration,'locked_main',portable.locked_main), \
             patch.object(integration,'sync_main',portable.sync_main):
            self.assertEqual(self.client.post(path+'/approve',json={},headers=self.headers('member')).status_code,403)
            self.assertEqual(self.client.get(path+'/diff',headers=self.headers('owner')).status_code,200)
            self.assertEqual(self.client.post(path+'/approve',json={},headers=self.headers('owner')).status_code,200)
            integrated=self.client.post(path+'/integrate',json={},headers=self.headers('owner'))
            self.assertEqual(integrated.status_code,200)
        self.assertEqual(integrated.json()['status'],'COMPLETED');self.assertEqual(calls,[1])
        new_main=self.git.read_ref(('heads','main'));self.assertNotEqual(new_main,self.base)
        return b, new_main

    def test_saved_handoff_api(self):
        from unittest.mock import Mock
        import stage9_git_adapter as portable
        from app.work_environment import SnapshotEditingSessions
        from app.workspace_provisioner import WorkspaceProvisioner, ProvisioningPolicy
        old, head = self._integrated_workspace()
        self.runtime.sessions = SnapshotEditingSessions(self.db)
        sid = self.runtime.sessions.open(self.member, old)['session_id']
        prov = WorkspaceProvisioner(Mock(), asynchronous=True)
        self.runtime.provisioner = prov
        payload = dict(previous_basis_id=old.id, session_id=sid)
        saved = {'main.txt': ('100644', b'synthetic edited file\n'), 'index.html': ('100644', b'local')}
        self.workspaces.saved_snapshot = lambda *_: dict(saved)
        init = Mock(side_effect=lambda target, base, bid, *_: self.workspaces.initialize(target, base, bid))
        self.workspaces.initialize_handoff = init
        def preview():
            return self.request('POST', '/environment/handoff-preview', payload)
        with patch.object(self.git, 'new_directory', side_effect=portable.directory), \
             patch('app.change_request_integration.IntegrationJournal', portable.PortableJournal):
            result = preview()
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['changes'], [{'path':'index.html', 'action':'add'}])
            body = dict(payload, request_id=str(uuid4()), handoff_digest=result.json()['handoff_digest'])
            def send():
                return self.request('POST', '/environment', body)
            self.git.run('update-ref', 'refs/heads/main', self.base, head)
            self.assertEqual(send().status_code, 409)
            self.git.run('update-ref', 'refs/heads/main', head, self.base)
            approval = self.db.query(models.ChangeRequestReview).one()
            approval.decision, approval.reason = 'CHANGES_REQUESTED', 'synthetic'
            self.db.commit()
            self.assertEqual(preview().json()['detail']['code'], 'HANDOFF_NOT_INTEGRATED')
            approval.decision, approval.reason = 'APPROVED', None
            self.db.commit()
            record = self.db.query(models.ChangeRequestIntegration).one()
            completed = record.integrated_at
            record.status, record.integrated_at = 'PREPARED', None
            self.db.commit()
            self.assertEqual(preview().json()['detail']['code'], 'HANDOFF_NOT_INTEGRATED')
            record.status, record.integrated_at = 'COMPLETED', completed
            self.db.commit()
            saved['new'] = ('100644', b'changed')
            self.assertEqual(send().json()['detail']['code'], 'HANDOFF_CHANGED')
            del saved['new']
            prov.policy = ProvisioningPolicy(max_total=1, max_per_member=1)
            self.assertEqual(send().json()['detail']['code'], 'PROVISIONING_RETAINED_CAPACITY_EXCEEDED')
            self.assertFalse(init.called)
            prov.policy = ProvisioningPolicy(max_total=1, max_per_member=1, max_retained=2)
            changed = dict(saved, **{'index.html': ('100644', b'changed')})
            with patch.object(self.workspaces, 'saved_snapshot', side_effect=[saved, saved, changed]):
                failed = send().json()
            self.assertEqual(failed, dict(request_id=body['request_id'], state='FAILED', basis_id=None,
                                          outcome='RECORDED', previous_basis_id=old.id))
            self.assertEqual(send().json(), failed)
            self.assertEqual(self.request('GET', '/environment/requests/' + body['request_id']).json(), failed)
            init.assert_not_called()
            prov.check_retained_capacity(self.db)
            body['request_id'] = str(uuid4())
            response = send()
            self.assertEqual(response.status_code, 200, response.text)
            new = self.db.get(models.WorkBasis, response.json()['basis_id'])
            self.assertEqual(new.base_commit, head)
            self.assertNotEqual(new.workspace_id, old.workspace_id)
            self.assertEqual(init.call_args.args[3][old.folder_path + '/index.html'], saved['index.html'])
            self.assertEqual(send().json()['basis_id'], new.id)
            init.assert_called_once()
            self.assertEqual(self.git.basis_ref(old.id), self.base)
            self.assertEqual(old.state, 'ACTIVE')
            self.assertEqual(self.git.main_commit(), head)


class WorkspacePlatformTests(unittest.TestCase):
    def test_windows_does_not_enable_linux_initializer(self):
        from app.workspace_files import LinuxWorkspaces
        if sys.platform=='linux':self.skipTest('Windows default-deny contract')
        with self.assertRaises(ProviderUnavailable):LinuxWorkspaces('/not-used',1001,1001,member_id=1,project_id=2)


class PreviewDiffTests(unittest.TestCase):
    def test_confirmation_diff_does_not_execute_html_or_code(self):
        from app.task_review import preview_diff
        result=preview_diff({'task/a':('100644',b'old\n')},{'task/a':('100644',b'<script>synthetic</script>\n')},[{'path':'task/a','change':'MODIFIED'}])
        self.assertIn('+<script>synthetic</script>',result['files'][0]['patch'])
        self.assertFalse(result['truncated'])

    def test_binary_confirmation_does_not_render_body(self):
        from app.task_review import preview_diff
        result=preview_diff({}, {'task/a':('100644',b'\0synthetic')},[{'path':'task/a','change':'ADDED'}])
        self.assertTrue(result['files'][0]['binary']);self.assertIsNone(result['files'][0]['patch'])

    def test_confirmation_diff_has_total_size_limit(self):
        from app.task_review import preview_diff
        from app.review_git import MAX_PATCH_BYTES
        result=preview_diff({}, {'task/a':('100644',b'x'*(MAX_PATCH_BYTES+10))},[{'path':'task/a','change':'ADDED'}])
        self.assertTrue(result['truncated']);self.assertLessEqual(len(result['files'][0]['patch'].encode()),MAX_PATCH_BYTES)


class IntegratedUnchangedTests(EnvironmentTests):
    def _setup_manifest_adapter(self, initial_files):
        import hashlib
        self.initial_manifest = {p: [m, hashlib.sha256(b).hexdigest()] for p, (m, b) in initial_files.items()}
        self.live_manifest = dict(self.initial_manifest)
        def unchanged(basis, *, expected_files=None):
            if self.live_manifest == self.initial_manifest:
                return True
            return expected_files is not None and self.live_manifest == expected_files
        self.workspaces.unchanged = unchanged

    def _create_integrated_submission(self, b, sub_files, *, integrated=True, member=None, generation=None):
        import hashlib
        from datetime import datetime
        sub_actor = member or self.member
        sid = self.open_session(b)
        tree = self.git.tree({k: v for k, v in sub_files.items()})
        commit_id = self.git.run('commit-tree', tree, '-p', b.base_commit, data=b'test submission\n').decode().strip()
        sub_id = str(uuid4())
        self.git.run('update-ref', 'refs/task-submissions/' + sub_id, commit_id, '0' * 40)
        permit_id = str(uuid4())
        self.db.add(models.SubmissionPermit(
            id=permit_id, token_digest=hashlib.sha256(sub_id.encode()).hexdigest(),
            student_id=sub_actor.id, team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            editing_session_id=sid, folder_path=b.folder_path, purpose='TASK_SUBMISSION',
            created_at=datetime.utcnow(), expires_at=datetime(2090, 1, 1), consumed_at=datetime.utcnow(),
        ))
        self.db.add(models.TaskSubmission(
            id=sub_id, student_id=sub_actor.id, team_id=self.team.id, project_id=self.project.id, task_id=self.task.id,
            request_id=str(uuid4()), editing_session_id=sid, permit_id=permit_id,
            permit_digest=hashlib.sha256(sub_id.encode()).hexdigest(), folder_path=b.folder_path,
            state='SUBMITTED', git_ref='refs/task-submissions/' + sub_id, commit_id=commit_id,
            file_count=len(sub_files), total_bytes=sum(len(v[1]) for v in sub_files.values()),
            created_at=datetime.utcnow(), submitted_at=datetime.utcnow(),
        ))
        self.db.add(models.WorkCaptureBinding(
            submission_id=sub_id, basis_id=b.id, workspace_id=b.workspace_id,
            source_generation=generation if generation is not None else b.source_generation,
            editing_session_id=sid,
        ))
        now = datetime.utcnow()
        cr = models.ChangeRequest(
            project_id=self.project.id, submitted_by=sub_actor.id, request_key=str(uuid4()), title='sub', description='d',
            git_ref='refs/task-submissions/' + sub_id, base_commit=b.base_commit, snapshot_commit=commit_id, state='OPEN',
        )
        self.db.add(cr); self.db.flush()
        self.db.add(models.TaskReviewConversion(
            submission_id=sub_id, basis_id=b.id, input_digest='0' * 64, recipe='{}',
            state='READY', generated_commit=commit_id, change_request_id=cr.id,
        ))
        if integrated:
            self.db.add(models.ChangeRequestIntegration(
                change_request_id=cr.id, project_id=self.project.id, operation_id=str(uuid4()),
                integrated_by=self.owner.id, status='COMPLETED', prepared_at=now, integrated_at=now,
                main_before=b.base_commit, main_after=commit_id,
            ))
        self.db.commit()
        expected = {
            p: [m, hashlib.sha256(self.git.blob(oid)).hexdigest()]
            for p, (m, oid) in self.git.entries(b.base_commit).items()
            if not p.startswith(b.folder_path + '/')
        }
        expected.update({p: [m, hashlib.sha256(body).hexdigest()] for p, (m, body) in sub_files.items()})
        return sid, expected

    def test_initial_state_allows_update(self):
        b = self.start(); sid = self.open_session(b)
        self._setup_manifest_adapter({'assignments/task-1/main.txt': ('100644', b'init\n')})
        r = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r.status_code, 200)

    def test_integrated_exact_match_allows_update(self):
        b = self.start()
        self._setup_manifest_adapter({'assignments/task-1/main.txt': ('100644', b'init\n')})
        sid, sub_manifest = self._create_integrated_submission(b, {'assignments/task-1/main.txt': ('100644', b'edited\n')}, integrated=True)
        self.live_manifest = dict(sub_manifest)
        r = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r.status_code, 200)

    def test_post_integration_edit_is_refused(self):
        import hashlib
        b = self.start()
        self._setup_manifest_adapter({'assignments/task-1/main.txt': ('100644', b'init\n')})
        sid, _ = self._create_integrated_submission(b, {'assignments/task-1/main.txt': ('100644', b'edited\n')}, integrated=True)
        self.live_manifest = {'assignments/task-1/main.txt': ['100644', hashlib.sha256(b'extra-edit\n').hexdigest()]}
        r = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['detail']['code'], 'UNSUBMITTED_CHANGES')

    def test_added_or_deleted_file_is_refused(self):
        import hashlib
        b = self.start()
        self._setup_manifest_adapter({'assignments/task-1/main.txt': ('100644', b'init\n')})
        sid, sub_manifest = self._create_integrated_submission(b, {'assignments/task-1/main.txt': ('100644', b'edited\n')}, integrated=True)
        self.live_manifest = {**sub_manifest, 'assignments/task-1/extra.txt': ['100644', hashlib.sha256(b'new\n').hexdigest()]}
        r_add = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r_add.json()['detail']['code'], 'UNSUBMITTED_CHANGES')
        self.live_manifest = {}
        r_del = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r_del.json()['detail']['code'], 'UNSUBMITTED_CHANGES')

    def test_unintegrated_submission_is_refused(self):
        b = self.start()
        self._setup_manifest_adapter({'assignments/task-1/main.txt': ('100644', b'init\n')})
        sid, sub_manifest = self._create_integrated_submission(b, {'assignments/task-1/main.txt': ('100644', b'edited\n')}, integrated=False)
        self.live_manifest = dict(sub_manifest)
        r = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['detail']['code'], 'UNSUBMITTED_CHANGES')

    def test_wrong_user_or_wrong_generation_is_refused(self):
        b = self.start()
        self._setup_manifest_adapter({'assignments/task-1/main.txt': ('100644', b'init\n')})
        sid, sub_manifest = self._create_integrated_submission(
            b, {'assignments/task-1/main.txt': ('100644', b'edited\n')},
            integrated=True, member=self.owner, generation=99,
        )
        self.live_manifest = dict(sub_manifest)
        r = self.request('POST', '/environment', {'request_id': str(uuid4()), 'previous_basis_id': b.id, 'session_id': sid})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['detail']['code'], 'UNSUBMITTED_CHANGES')

    def test_validate_manifest_rejects_arbitrary_hashes(self):
        from app.workspace_rpc import validate_manifest
        from app.submission_provider import ProviderUnavailable
        with self.assertRaises(ProviderUnavailable):
            validate_manifest({'assignments/task-1/main.txt': ['100644', 'not-a-sha256']})
        with self.assertRaises(ProviderUnavailable):
            validate_manifest({'../escape': ['100644', 'a' * 64]})
