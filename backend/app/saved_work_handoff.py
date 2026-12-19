"""統合済み固定収集と保存内容から、別の作業基準への引継ぎを行う。"""


class HandoffConflict(ValueError):
    """共有側と保存側の変更が競合、または削除証拠が不足している。"""


def plan_handoff(integrated, saved, shared, *, deletions=()):
    """統合に使った固定収集からの変更だけを、共有HEADの複製に適用する。"""
    deleted = set(deletions)
    if deleted != integrated.keys() - saved.keys():
        raise HandoffConflict('削除対象と削除証拠が一致しません')
    missing = object()
    result = dict(shared)
    for path in sorted(integrated.keys() | saved.keys()):
        base = integrated.get(path, missing)
        local = saved.get(path, missing)
        current = shared.get(path, missing)
        if local == base or local == current:
            continue
        if current != base:
            raise HandoffConflict(path)
        if local is missing:
            del result[path]
        else:
            result[path] = local
    for path in result:
        parts = path.split('/')
        if any('/'.join(parts[:i]) in result for i in range(1, len(parts))):
            raise HandoffConflict(path)
    return result


def plan_workspace(git, folder, integrated_commit, expected_head, saved, *, deletions=()):
    """管理Gitロック内で、照合済みの統合記録と担当範囲の保存スナップショットを使う。"""
    import re
    from app.task_review import checked_files
    if not all(re.fullmatch('[0-9a-f]{40}', oid) for oid in (integrated_commit, expected_head)):
        raise HandoffConflict('コミットIDが不正です')
    if git.main_commit() != expected_head:
        raise HandoffConflict('共有HEADが変更されました')
    if git.run('merge-base', integrated_commit, expected_head).strip() != integrated_commit.encode():
        raise HandoffConflict('統合履歴を確認できません')
    integrated = checked_files(git, integrated_commit)
    shared = checked_files(git, expected_head)
    return _scoped_plan(folder, integrated, shared, saved, deletions)


def _scoped_plan(folder, integrated, shared, saved, deletions):
    from app.review_git import valid_path
    from app.submission_scope import normalize_folder_path
    from app.task_review import eligible
    from app.workspace_rpc import encode_snapshot
    prefix = normalize_folder_path(folder) + '/'
    scoped = {p: v for p, v in integrated.items() if p.startswith(prefix) and eligible(p[len(prefix):])}
    local = {}
    for path, content in saved.items():
        if not eligible(valid_path(path)):
            raise HandoffConflict('引継ぎ対象外のファイルです')
        # 正式収集は常に100644。統合時と同様、既存の実行属性はGit側から引き継ぐ。
        mode = scoped.get(prefix + path, ('100644', b''))[0]
        local[prefix + path] = (mode, content[1])
    encode_snapshot(local)
    result = plan_handoff(scoped, local, shared, deletions={prefix + valid_path(p) for p in deletions})
    encode_snapshot(result)
    return result


def _integrated(service, git, actor, old, target):
    from app import models as m
    from app.change_request_reviews import verify_snapshot
    from app.change_request_integration import check_record, IntegrationJournal
    from app.integration_git import verify_completed_main, operation_manifest
    from app.task_review import TaskReviewError

    db = service.db
    def refuse():
        raise TaskReviewError('HANDOFF_NOT_INTEGRATED')

    # 最新の収集が未確定なら、古い統合結果へのフォールバックを禁止する。
    submissions = db.query(m.TaskSubmission).join(
        m.WorkCaptureBinding, m.WorkCaptureBinding.submission_id == m.TaskSubmission.id
    ).filter(m.WorkCaptureBinding.basis_id == old.id)
    latest = submissions.order_by(m.TaskSubmission.created_at.desc()).limit(2).all()
    if (not latest or latest[0].state != 'SUBMITTED'
            or len(latest) == 2 and latest[0].created_at == latest[1].created_at
            or submissions.filter(m.TaskSubmission.state == 'PROCESSING').first()
            or db.query(m.ChangeRequestIntegration).filter_by(project_id=old.project_id, status='PREPARED').first()):
        refuse()
    source = service._submission(git, actor, old, target, latest[0].id)
    conversion = db.get(m.TaskReviewConversion, source.id, populate_existing=True)
    if not conversion or conversion.state != 'READY' or conversion.basis_id != old.id or not conversion.change_request_id:
        refuse()
    key = conversion.change_request_id
    cr = db.get(m.ChangeRequest, key, populate_existing=True)
    approval = db.query(m.ChangeRequestReview).filter_by(change_request_id=key).one_or_none()
    integration = db.get(m.ChangeRequestIntegration, key, populate_existing=True)
    if (not cr or cr.project_id != old.project_id or cr.submitted_by != actor.id
            or cr.base_commit != old.base_commit or cr.snapshot_commit != conversion.generated_commit
            or not approval or approval.decision != 'APPROVED' or approval.reviewer_id == actor.id
            or not integration or integration.status != 'COMPLETED'):
        refuse()
    check_record(integration, cr)
    verify_snapshot(git, cr)
    with git.new_directory(git.project, 'integration-journal') as directory:
        journal = IntegrationJournal(git, directory)
        if journal.read() is not None or journal.read(integration.operation_id + '.json') != operation_manifest(integration):
            refuse()
    return source, integration, verify_completed_main(git, integration)


def _manifest(files):
    import hashlib
    return {path: [mode, hashlib.sha256(body).hexdigest()] for path, (mode, body) in files.items()}


def prepare_handoff(runtime, actor, team, project, task, previous, session_id, request_id=None, confirmation=None,
                    *, local=None):
    """確認と確定で同じ証跡を再計算し、受付後の不明な結果は照会だけに限定する。"""
    import json
    from uuid import uuid4
    from sqlalchemy.exc import IntegrityError
    from app import models as m
    from app.editor_availability import closed_editor_state
    from app.submissions import lock_target
    from app.submission_provider import ProviderUnavailable
    from app.task_review import TaskReviewError, checked_files, digest, eligible
    from app.workspace_provisioner import WorkspaceProvisioner
    from app.work_environment import SnapshotEditingSessions

    service, prov = runtime.service, runtime.provisioner
    db = service.db
    local_digest = None
    if local is not None:
        from app import local_files
        if hasattr(local, 'export_id'):
            selected = local_files.selection(local)
            local_digest = local_files.selection_digest(local, selected)
    if not isinstance(runtime.sessions, SnapshotEditingSessions) or not isinstance(prov, WorkspaceProvisioner):
        raise TaskReviewError('HANDOFF_UNAVAILABLE')
    with service.session_factory(project) as git:
        target = lock_target(db, actor, team, project, task)
        operations = db.query(m.WorkEnvironmentOperation).filter_by(member_id=actor.id)
        if request_id:
            existing = operations.filter_by(request_id=request_id).first()
            if existing:
                record = json.loads(existing.handoff_record) if existing.handoff_record else {}
                if (not record or record.get('digest') != confirmation or record.get('local_digest') != local_digest
                        or (existing.team_id, existing.project_id, existing.task_id, existing.previous_basis_id,
                            existing.editing_session_id) != (team, project, task, previous, session_id)):
                    raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT')
                return runtime.operation_public(existing)
        if operations.filter_by(project_id=project, task_id=task).filter(
                m.WorkEnvironmentOperation.state.in_(('PRE_RPC', 'PROCESSING'))).first():
            raise TaskReviewError('ENVIRONMENT_OUTCOME_UNKNOWN')
        old = db.get(m.WorkBasis, previous, populate_existing=True)
        if not old or (old.member_id, old.team_id, old.project_id, old.task_id) != (actor.id, team, project, task):
            raise TaskReviewError('WORK_BASIS_NOT_FOUND')
        latest = db.query(m.WorkBasis).filter_by(member_id=actor.id, team_id=team, project_id=project,
            task_id=task, state='ACTIVE').order_by(m.WorkBasis.created_at.desc()).first()
        if latest != old or closed_editor_state(db, old.workspace_id) is not None:
            raise TaskReviewError('WORK_BASIS_INACTIVE')
        old, target = service._basis(git, actor, previous)

        def read_saved():
            if local is not None:
                from app.task_review_api import require_current_editor_password, require_editor_available
                require_current_editor_password(db, old.workspace_id, old.source_generation)
                require_editor_available(db, old.workspace_id)
            session = runtime.sessions.verify(target, session_id, old.source_generation)
            if (session.basis_id, session.workspace_id) != (previous, old.workspace_id):
                raise TaskReviewError('EDIT_SESSION_UNVERIFIED')
            return service.workspaces.saved_snapshot(old, session_id)

        # 初回提出前のみ、正式な作業基準を起点にできる。収集履歴があれば
        # 既存の承認・統合証跡の検証を省略しない。
        if local is not None and not db.query(m.WorkCaptureBinding).filter_by(basis_id=previous).first():
            source = integration = None
            head = git.main_commit()
            origin = old.base_commit
            if (db.query(m.ChangeRequestIntegration).filter_by(project_id=project, status='PREPARED').first()
                    or git.run('merge-base', origin, head).strip() != origin.encode()):
                raise TaskReviewError('HANDOFF_CONFLICT')
        else:
            source, integration, head = _integrated(service, git, actor, old, target)
            origin = integration.main_after
        saved = read_saved()
        prefix = old.folder_path + '/'
        baseline = checked_files(git, head)
        integrated = baseline if head == origin else checked_files(git, origin)
        prior = {p[len(prefix):]: v for p, v in integrated.items() if p.startswith(prefix) and eligible(p[len(prefix):])}
        if source:
            captured = checked_files(git, source.commit_id)
            if captured != {p: ('100644', content) for p, (_, content) in prior.items()}:
                raise TaskReviewError('HANDOFF_NOT_INTEGRATED')
        candidate = saved
        if local is not None:
            binding = digest([service._basis_record(old), origin])
            if local_digest is None:
                return local_files.export_files(db, old, binding, head, saved, _manifest(saved))
            receipt = db.get(m.LocalFileExport, str(local.export_id), populate_existing=True)
            if not receipt or receipt.basis_id != previous or receipt.binding != binding:
                raise TaskReviewError('LOCAL_EXPORT_INVALID')
            if receipt.head != head:
                raise TaskReviewError('HANDOFF_CHANGED')
            candidate, preview = local_files.merge_selection(json.loads(receipt.manifest), saved, selected)
            if (prior.keys() - candidate.keys()) - set(local.deletions):
                raise TaskReviewError('LOCAL_CONFLICT')
        # 不在だけでは削除しない。削除候補は確認画面で明示し、確定時に同じ一覧を再照合する。
        deleted = sorted(prior.keys() - candidate.keys())
        try:
            planned = _scoped_plan(old.folder_path, integrated, baseline, candidate, deleted)
        except HandoffConflict:
            raise TaskReviewError('HANDOFF_CONFLICT') from None
        if local is not None:
            # 取得時の内容から基準へ戻す編集は、共有側との比較だけでは「変更なし」に
            # 見える。確認した変更・削除がすべて最終生成物に残る場合だけ受け付ける。
            for change in preview['changes']:
                path = change['path']
                actual = planned.get(prefix + path)
                if (actual[1] if actual else None) != selected[path]:
                    raise TaskReviewError('LOCAL_CONFLICT')
        changes = [{'path': p[len(prefix):], 'action': 'delete' if p not in planned else
                    'add' if p not in baseline else 'update'}
                   for p in sorted(planned.keys() | baseline.keys()) if planned.get(p) != baseline.get(p)]
        if not changes and local is None:
            raise TaskReviewError('HANDOFF_NO_CHANGES')
        evidence = dict(basis=previous, workspace=old.workspace_id, generation=old.source_generation,
                        submission=source.id if source else None, integration=integration.operation_id if integration else None, integrated=origin,
                        head=head, saved=digest(_manifest(saved)), result=digest(_manifest(planned)),
                        baseline=digest(_manifest(baseline)))
        if local is not None:
            evidence.update(local_digest=local_digest, export_id=receipt.id, session=session_id)
        token = digest(evidence)
        if not request_id:
            if local is not None:
                return dict(preview, handoff_digest=token)
            return {'handoff_digest': token, 'changes': changes}
        if token != confirmation:
            raise TaskReviewError('HANDOFF_CHANGED')
        if git.main_commit() != head or read_saved() != saved:
            raise TaskReviewError('HANDOFF_CHANGED')
        basis_id = str(uuid4())
        op = m.WorkEnvironmentOperation(id=str(uuid4()), request_id=request_id, member_id=actor.id,
            team_id=team, project_id=project, task_id=task, previous_basis_id=previous,
            editing_session_id=session_id, result_basis_id=basis_id, base_commit=head, state='PROCESSING',
            handoff_record=json.dumps(dict(evidence, digest=token), sort_keys=True))
        operation_id = op.id
        with prov._capacity_reservation_lock(db):
            prov._check_capacity(db, actor.id)
            db.add(op)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise TaskReviewError('ENVIRONMENT_REQUEST_CONFLICT') from None
        try:
            # この範囲では保存内容の照合だけを行い、初期化は呼び出さない。
            try:
                if (lock_target(db, actor, team, project, task) != target
                        or git.main_commit() != head or read_saved() != saved):
                    raise HandoffConflict()
            except Exception:
                db.rollback()
                with prov._capacity_reservation_lock(db):
                    changed = db.query(m.WorkEnvironmentOperation).filter_by(
                        id=operation_id, request_id=request_id, state='PROCESSING',
                        result_basis_id=basis_id, base_commit=head,
                    ).update({'state': 'FAILED', 'result_basis_id': None}, synchronize_session=False)
                    if changed != 1:
                        raise ProviderUnavailable('Handoff state changed')
                    db.commit()
                return runtime.operation_public(db.get(m.WorkEnvironmentOperation, operation_id, populate_existing=True))

            # 呼出し開始以降は、送信有無を証明できない例外も照会対象として残す。
            proof = service.workspaces.initialize_handoff(target, head, basis_id, planned, request_id, baseline)
            if proof.workspace_id == old.workspace_id or git.main_commit() != head or read_saved() != saved:
                raise HandoffConflict()
            new = service._register_basis(git, actor, target, head, basis_id, proof)
            op.state = 'CONFIRMED'
            db.commit()
        except Exception:
            db.rollback()
            raise ProviderUnavailable('Handoff outcome unknown') from None
    return runtime.finish_preparation(actor, op, new)
