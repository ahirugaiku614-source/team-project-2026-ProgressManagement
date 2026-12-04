"""合成PostgreSQLの新規schemaだけで、製品gateの共有ロックと更新拒否を実証する。

既存のdefault schemaはmarkerを読むだけ。作成した試験schemaは削除せず保持する。
資格情報・SQL値・利用者ファイルは出力しない。
"""
import json,threading,time
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine,text
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError
from app.db.database import engine as existing
from app import models as m
from app.submissions import lock_target,lock_target_readonly
from app.submission_targets import TargetForbidden


def run():
    assert existing.url.get_backend_name()=='postgresql' and existing.url.database.startswith('stage10_synthetic_')
    with existing.connect() as c:assert c.execute(text('SELECT purpose FROM stage10_synthetic_fixture')).scalars().all()==['SYNTHETIC_ONLY']
    schema='stage11_gate_locks_'+uuid4().hex
    with existing.begin() as c:c.execute(text('CREATE SCHEMA "'+schema+'"'))
    engine=create_engine(existing.url,connect_args={'options':'-c search_path='+schema})
    with engine.connect() as c:assert c.execute(text('SELECT current_schema()')).scalar()==schema
    m.Base.metadata.create_all(engine)
    with Session(engine) as db:
        a=m.User(firebase_uid='synthetic-gate-a',email='gate-a@example.com');b=m.User(firebase_uid='synthetic-gate-b',email='gate-b@example.com')
        team=m.Team(name='gate concurrency synthetic',invite_code=uuid4().hex)
        db.add_all([a,b,team]);db.flush()
        db.add_all([m.TeamMember(team_id=team.id,user_id=a.id,role='member'),m.TeamMember(team_id=team.id,user_id=b.id,role='owner')])
        project=m.Project(team_id=team.id,created_by=b.id,name='gate synthetic')
        task=m.Task(team_id=team.id,user_id=b.id,assignee_id=a.id,title='gate synthetic',status=m.TaskStatus.TODO)
        db.add_all([project,task]);db.flush()
        db.add(m.TaskSubmissionTarget(task_id=task.id,project_id=project.id,student_id=a.id,folder_path='tasks/a',registered_by=b.id));db.commit()
        ids=(a.id,b.id,team.id,project.id,task.id)
    aid,bid,tid,pid,taskid=ids;entered=threading.Event();release=threading.Event();checks={}
    def shared():
        with Session(engine) as db:
            lock_target_readonly(db,db.get(m.User,aid),tid,pid,taskid);entered.set();release.wait(8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as db:
            lock_target_readonly(db,db.get(m.User,aid),tid,pid,taskid)
            future=pool.submit(shared)
            assert entered.wait(1.5);checks['parallel_share_checks']=True
            statements={
                'assignment':'UPDATE tasks SET assignee_id=:other WHERE id=:task',
                'membership':'DELETE FROM team_members WHERE user_id=:member AND team_id=:team',
                'project':'UPDATE projects SET name=\'attempt\' WHERE id=:project',
                'target':'UPDATE task_submission_targets SET folder_path=\'attempt\' WHERE task_id=:task',
            }
            for name,sql in statements.items():
                with engine.connect() as c:
                    try:
                        c.execute(text("SET LOCAL lock_timeout='200ms'"))
                        c.execute(text(sql),{'other':bid,'task':taskid,'member':aid,'team':tid,'project':pid})
                        raise AssertionError('Concurrent write must be blocked')
                    except OperationalError as e:assert e.orig.pgcode=='55P03';checks[name+'_blocked']=True
                    finally:c.rollback()
        release.set();future.result(timeout=3)
    # 通常の提出側は従来の排他ロックを維持し、読取り側もその確定を待つ。
    entered.clear();release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as db:
            lock_target(db,db.get(m.User,aid),tid,pid,taskid)
            future=pool.submit(shared)
            assert not entered.wait(.2)
        assert entered.wait(1.5);release.set();future.result(timeout=3);checks['writer_remains_exclusive']=True
    with engine.begin() as c:c.execute(text('UPDATE tasks SET assignee_id=:other WHERE id=:task'),{'other':bid,'task':taskid})
    with Session(engine) as db:
        try:lock_target_readonly(db,db.get(m.User,aid),tid,pid,taskid)
        except TargetForbidden:checks['old_assignee_denied']=True
        else:raise AssertionError('Old assignee must be denied')
    engine.dispose()
    print(json.dumps({'schema':schema,'checks':checks,'passed':len(checks),'existing_tables_untouched':True}))

if __name__=='__main__':run()
