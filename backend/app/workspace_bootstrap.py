"""固定設定から初期化RPC・管理側アダプター・socket gatewayを構築する。

通常mainから自動接続しない。実editor authorityは未成立なので、bootstrapでも
セッション検証や提出を有効化しない。HTTP入力・任意モジュール名を設定に使わない。
"""
import json
import os
import stat
import sys

from app.submission_ledger import private_storage
from app.submission_rpc import RPCKeys,target_from,reject


def private_bytes(path,limit):
    identity=private_storage(path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if (info.st_dev,info.st_ino)!=identity:reject()
        data=os.read(fd,limit+1)
        if len(data)>limit:reject()
        return data
    finally:os.close(fd)


def keys_from(settings):
    keys=[private_bytes(settings[name],64) for name in ('request_key_file','response_key_file','authorization_key_file')]
    if any(not 32<=len(key)<=64 for key in keys) or len(set(keys))!=3:reject()
    return RPCKeys(*keys[:2]),keys[2]


def configured_workspace_server(settings,*,enabled=False):
    # 非Linux・未承認設定ならファイルを読む前に拒否する。
    if enabled is not True or sys.platform!='linux' or os.geteuid()==0:reject()
    from app.workspace_rpc import WorkspaceRPCServer,WorkspaceAuthorizationVerifier,MAX_FRAME
    from app.workspace_journal import WorkspaceJournal
    from app.submission_server import UDSServer
    from app.workspace_files import LinuxWorkspaces
    target=target_from(settings['target'])
    extra_targets=[target_from(item) for item in settings.get('targets',())]
    allowed_targets=[target,*extra_targets]
    if any((t.student_id,t.project_id)!=(target.student_id,target.project_id) for t in allowed_targets):reject()
    LinuxWorkspaces(settings['root'],settings['owner_uid'],settings['owner_gid'],
        member_id=target.student_id,project_id=target.project_id)
    keys,auth=keys_from(settings)
    journal=WorkspaceJournal(settings['journal'])  # 欠落を自動provisionしない。
    dynamic_targets=bool(settings.get('dynamic_targets',False))
    handler=WorkspaceRPCServer(keys,target,settings['root'],settings['owner_uid'],settings['owner_gid'],
        journal,WorkspaceAuthorizationVerifier(auth,target,allowed_targets=allowed_targets,dynamic_targets=dynamic_targets),
        allowed_targets=allowed_targets,dynamic_targets=dynamic_targets)
    return UDSServer(settings['endpoint'],handler,settings['client_uid'],settings['client_gid'],
                     enabled=True,timeout=10,max_request=MAX_FRAME)


def build_backend_environment(db,actor,storage,settings,*,enabled=False,sessions=None):
    if enabled is not True or sys.platform!='linux':reject()
    from app.workspace_rpc import RemoteWorkspaces,WorkspaceAuthorizationIssuer,MAX_FRAME
    from app.submission_uds import UnixSocketTransport
    from app.workspace_files import MappedWorkspaces
    from app.task_review import TaskReviewService
    from app.work_environment import WorkEnvironment,SnapshotEditingSessions
    session_service=sessions if sessions is not None else SnapshotEditingSessions(db)
    adapters={}
    dynamic_factory=None
    for config in settings:
        if config.get('dynamic_targets') is True:
            keys,auth=keys_from(config)
            dyn_client=RemoteWorkspaces(keys,UnixSocketTransport(config['endpoint'],config['owner_uid'],enabled=True,max_request=MAX_FRAME),
                WorkspaceAuthorizationIssuer(db,actor,auth),member_id=actor.id,project_id=0,dynamic_targets=True)
            def verify_dyn_capture(basis,row):
                from app.submission_authorization import SnapshotSession
                from app.submission_scope import SubmissionTarget
                expected=SubmissionTarget(basis.team_id,basis.project_id,basis.task_id,basis.member_id,basis.folder_path)
                if expected.student_id!=actor.id:return False
                evidence=session_service.verify(expected,row.editing_session_id,basis.source_generation)
                return (type(evidence) is SnapshotSession and row.student_id==actor.id
                        and (evidence.basis_id,evidence.workspace_id)==(basis.id,basis.workspace_id))
            dyn_client.collection_verifier=verify_dyn_capture
            dynamic_factory=lambda member, project, c=dyn_client: c if member==actor.id else None
            continue
        target=target_from(config['target'])
        if target.student_id!=actor.id:continue
        keys,auth=keys_from(config)
        client=RemoteWorkspaces(keys,UnixSocketTransport(config['endpoint'],config['owner_uid'],enabled=True,max_request=MAX_FRAME),
            WorkspaceAuthorizationIssuer(db,actor,auth),member_id=target.student_id,project_id=target.project_id)
        # workspace証拠と方式CのDBセッションを照合する。dirty値は作らない。
        def verify_capture(basis,row,bound_project=target.project_id):
            from app.submission_authorization import SnapshotSession
            from app.submission_scope import SubmissionTarget
            expected=SubmissionTarget(basis.team_id,basis.project_id,basis.task_id,basis.member_id,basis.folder_path)
            if expected.student_id!=actor.id or expected.project_id!=bound_project:return False
            evidence=session_service.verify(expected,row.editing_session_id,basis.source_generation)
            return (type(evidence) is SnapshotSession and row.student_id==actor.id
                    and (evidence.basis_id,evidence.workspace_id)==(basis.id,basis.workspace_id))
        client.collection_verifier=verify_capture
        if (actor.id,target.project_id) in adapters:reject()
        adapters[(actor.id,target.project_id)]=client
    service=TaskReviewService(db,storage,workspaces=MappedWorkspaces(adapters,dynamic_adapter=dynamic_factory))
    # 方式CのDBセッションを使用する。収集providerとgatewayの実接続は別途承認。
    return WorkEnvironment(service,session_service,editor_gateway=False)


def install_backend(app,member_resolver,settings,*,enabled=False,collectors=(),gateway_enabled=False,sessions_factory=None,provisioner=None,collector_templates=None):
    """起動管理者が固定設定で呼ぶ。認証・DB依存は既存関数をそのまま使う。"""
    if enabled is not True:reject()
    lease_only=os.environ.get('PHASE1_LEASE_BACKEND_ONLY')=='1'
    if provisioner is not None and getattr(provisioner,'enabled',False):
        # 本番と同じ配備入口でも、HTTPは永続受付だけを行う。lease専用processは実行しない。
        provisioner.asynchronous=True
    from fastapi import Depends,Request
    from app.db.database import get_db, SessionLocal
    from app.project_storage import get_project_storage
    from app.task_review_api import get_work_environment,get_task_review_service,get_review_sessions,get_gateway_environment
    if type(gateway_enabled) is not bool:reject()
    if lease_only:
        class _LeaseOnlyPathMiddleware:
            def __init__(self,asgi_app):
                self.asgi_app=asgi_app
            async def __call__(self,scope,receive,send):
                if scope['type']=='http' and not scope.get('path','').startswith('/api/editor-gateway/'):
                    body=b'{"detail":{"code":"LEASE_ONLY_ENDPOINT"}}'
                    await send({'type':'http.response.start','status':404,'headers':[(b'content-type',b'application/json'),(b'cache-control',b'no-store'),(b'content-length',str(len(body)).encode())]})
                    await send({'type':'http.response.body','body':body})
                    return
                await self.asgi_app(scope,receive,send)
        app.add_middleware(_LeaseOnlyPathMiddleware)
    def runtime(request:Request,actor=Depends(member_resolver),db=Depends(get_db),storage=Depends(get_project_storage)):
        selected=sessions_factory(db,request) if sessions_factory else None
        result=build_backend_environment(db,actor,storage,settings,enabled=True,sessions=selected)
        result.editor_gateway=gateway_enabled
        if provisioner is not None:
            result.provisioner=provisioner
        return result
    def service(current=Depends(runtime)):return current.service
    def sessions(current=Depends(runtime)):return current.sessions
    app.dependency_overrides[get_work_environment]=runtime
    app.dependency_overrides[get_task_review_service]=service
    app.dependency_overrides[get_review_sessions]=sessions
    from app.task_review import TaskReviewService
    from app.work_environment import WorkEnvironment,SnapshotEditingSessions
    from app.submissions import lock_target_readonly
    # cookie gateにはTeam付きFirebase依存を要求しない。既存capability検証が
    # actor・workspace・sessionをDBから特定する。通常APIの認証は変更しない。
    async def gateway(request:Request):
        override=app.dependency_overrides.get(get_db)
        owns_db=override is None
        gen=None
        if owns_db:
            db=SessionLocal()
        else:
            raw=override()
            if hasattr(raw,'__next__'):
                gen=raw
                db=next(gen)
            else:
                db=raw
        try:
            # gateはDBのcapabilityと現権限だけを読み、Git・初期化先には接続しない。
            selected=sessions_factory(db,request) if sessions_factory else SnapshotEditingSessions(db)
            # このfactoryは要求ごとの新規session検証器を作る。書込みAPIと共有しない。
            selected.target_locker=lock_target_readonly
            env=WorkEnvironment(TaskReviewService(db),selected,editor_gateway=gateway_enabled)
            env._owns_gateway_db=owns_db
            yield env
        finally:
            if gen is not None:
                try:gen.close()
                except Exception:pass
    app.dependency_overrides[get_gateway_environment]=gateway
    from contextlib import asynccontextmanager
    from app.db.database import warm_postgres_pool
    previous_lifespan=getattr(app.router,'lifespan_context',None)
    @asynccontextmanager
    async def _warm_lifespan(target_app):
        warmed_count=warm_postgres_pool()
        if warmed_count>0:
            from app.db.prepared import ensure_prepared
            from app.task_review_api import _POSTGRES_GATE_ACCESS_AND_LOCK_SQL
            from app.work_environment import _POSTGRES_REFRESH_SESSION_SQL
            specs=(
                ('p1_gate_access_lock_v2','text, text, timestamp',_POSTGRES_GATE_ACCESS_AND_LOCK_SQL,('digest','workspace_id','now')),
                ('p1_refresh_session_v1','text',_POSTGRES_REFRESH_SESSION_SQL,('session_id',)),
            )
            warm_sessions=[]
            try:
                for _ in range(warmed_count):
                    s=SessionLocal()
                    warm_sessions.append(s)
                    ensure_prepared(s,specs)
            except Exception:
                pass
            finally:
                for s in warm_sessions:
                    try:
                        s.close()
                    except Exception:
                        pass
        if not lease_only and provisioner is not None and getattr(provisioner,'enabled',False):
            run_reconcile=True
            lock_fd=None
            try:
                import fcntl
                lock_path='/tmp/p1_reconcile.lock'
                lock_fd=open(lock_path,'w')
                try:
                    fcntl.flock(lock_fd.fileno(),fcntl.LOCK_EX)
                except OSError:
                    run_reconcile=False
            except ImportError:
                pass
            try:
                if run_reconcile:
                    db=SessionLocal()
                    try:
                        provisioner.reconcile_on_startup(db)
                    finally:
                        db.close()
            finally:
                if lock_fd is not None:
                    try:lock_fd.close()
                    except Exception:pass
        runner=None
        if not lease_only and provisioner is not None and getattr(provisioner,'asynchronous',False):
            from app.provisioning_jobs import ProvisioningRunner
            target_app.state.has_provisioning_runner = True
            runner=ProvisioningRunner(provisioner,SessionLocal);runner.start()
        try:
            if previous_lifespan is not None:
                async with previous_lifespan(target_app) as state:
                    yield state
            else:
                yield
        finally:
            if runner is not None:runner.close()
    app.router.lifespan_context=_warm_lifespan
    if collectors or collector_templates:
        from app.snapshot_runtime import configured_snapshot_provider
        from app.submission_provider import get_submission_provider
        def provider(request:Request,actor=Depends(member_resolver),db=Depends(get_db),storage=Depends(get_project_storage)):
            from app import models
            basis=db.get(models.WorkBasis,str(request.path_params.get('basis_id','')),populate_existing=True)
            if basis is None or basis.member_id!=actor.id:reject()
            matches=[c for c in collectors if c['workspace_id']==basis.workspace_id]
            if len(matches)==1:
                selected_cfg=matches[0]
            elif len(matches)==0 and collector_templates and (str(actor.id) in collector_templates or 'default' in collector_templates):
                prov=db.query(models.WorkWorkspaceProvisioning).filter_by(
                    basis_id=basis.id,workspace_id=basis.workspace_id,state='READY').first()
                if prov is None or not prov.collector_endpoint:reject()
                tpl=dict(collector_templates.get(str(actor.id)) or collector_templates['default'])
                selected_cfg={
                    'authorization_key_file':tpl['authorization_key_file'],
                    'request_key_file':tpl['request_key_file'],
                    'response_key_file':tpl['response_key_file'],
                    'client_ledger':tpl['client_ledger'],
                    'owner_uid':int(tpl['owner_uid']),
                    'collector_id':f'auto-col-{basis.workspace_id[:12]}',
                    'endpoint':prov.collector_endpoint,
                    'generation':basis.source_generation,
                    'workspace_id':basis.workspace_id,
                    'target':{
                        'team_id':basis.team_id,
                        'project_id':basis.project_id,
                        'task_id':basis.task_id,
                        'student_id':basis.member_id,
                        'folder_path':basis.folder_path,
                    },
                }
            else:
                reject()
            selected=sessions_factory(db,request) if sessions_factory else None
            return configured_snapshot_provider(db,actor,storage,basis.id,selected_cfg,enabled=True,sessions=selected)
        app.dependency_overrides[get_submission_provider]=provider


def socket_gateway_main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--settings',required=True)
    parser.add_argument('--approved-isolated',action='store_true')
    args=parser.parse_args()
    if not args.approved_isolated or sys.platform!='linux' or os.geteuid()==0:reject()
    from app.editor_socket_gateway import BROWSER_MESSAGE_LIMIT,SocketGateway,FixedLeaseCheck,create_app
    import uvicorn
    config=json.loads(private_bytes(args.settings,65536))
    routes_file=config.get('routes_file')
    resolver=None
    if routes_file:
        def resolver(workspace_id):
            try:
                data=json.loads(open(routes_file,'r',encoding='utf-8').read())
                return data.get(workspace_id) if isinstance(data,dict) else None
            except Exception:
                return None
    manager_endpoint=os.environ.get('LEASE_CHECK_ENDPOINT') or config['manager']
    gateway=SocketGateway(config['targets'],config['origin'],FixedLeaseCheck(manager_endpoint),
        enabled=True,upstream_cookie_names=config.get('upstream_cookie_names',[]),target_resolver=resolver)
    uvicorn.run(create_app(gateway),host='0.0.0.0',port=8090,access_log=False,log_level='warning',
                limit_concurrency=32,ws_max_size=BROWSER_MESSAGE_LIMIT,ws_max_queue=8)


if __name__=='__main__':
    import argparse,signal
    parser=argparse.ArgumentParser();parser.add_argument('--settings',required=True)
    parser.add_argument('--approved-isolated',action='store_true');args=parser.parse_args()
    if not args.approved_isolated:reject()
    settings=json.loads(private_bytes(args.settings,65536))
    server=configured_workspace_server(settings,enabled=True)
    stopped=[]
    for signum in (signal.SIGTERM,signal.SIGINT):signal.signal(signum,lambda *_:stopped.append(True))
    server.serve(lambda:bool(stopped))
