import test from 'node:test'
import assert from 'node:assert/strict'
import {createWorkflow, initialState} from '../src/code-sharing/workflow.mjs'
import {createApi} from '../src/code-sharing/api.mjs'

// 時刻とタイマーだけを制御し、製品の接続・更新・失敗処理を実行する。
// Cookie値をJavaScriptで読み取る実装や、認証を省略するfixtureは追加しない。
const basis='11111111-1111-4111-8111-111111111111'
const workspace='22222222-2222-4222-8222-222222222222'
const session='33333333-3333-4333-8333-333333333333'
function fixture() {
  let clock=Date.parse('2026-11-30T00:00:00Z'), failure=null, reply=null, wait=null
  const timers=new Map(), calls=[]
  const state=initialState()
  Object.assign(state,{me:{id:1},membership:true,teamId:1,projectId:1,taskId:1,basis:{id:basis,workspace_id:workspace,state:'ACTIVE'}})
  const request=async(path,options={})=>{
    calls.push({path,...options})
    if(path.endsWith('/editing-sessions')) return {session_id:session,expires_at:new Date(clock+600000).toISOString()}
    if(path.endsWith('/editor-access')) {
      if(wait)await wait
      if(failure) return createApi({
        getToken: async () => 'synthetic-token',
        fetchImpl: async () => new Response(JSON.stringify({detail:{code:failure.code}}), {status:failure.status}),
      })(path, options)
      return reply ?? {url:'/code-server/'+workspace+'/',expires_at:new Date(clock+60000).toISOString()}
    }
    throw new Error('未定義の合成API')
  }
  const model=createWorkflow({request,state,now:()=>clock,
    scheduleEditorLease:(fn,ms)=>{const id={};timers.set(id,{fn,ms});return id},
    cancelEditorLease:id=>timers.delete(id)})
  const tick=async()=>{const [id,t]=timers.entries().next().value;timers.delete(id);clock+=t.ms;await t.fn()}
  return {model,state,timers,calls,tick,fail:value=>{failure=value},reply:value=>{reply=value},wait:value=>{wait=value},advance:ms=>{clock+=ms}}
}

test('明示接続前はCookie更新を開始しない',async()=>{
  const f=fixture();await f.model.connectSession()
  assert.equal(f.timers.size,0);assert.equal(f.calls.length,1)
})
test('接続後は60秒未満で同じ認証セッションの権限を再検査する',async()=>{
  const f=fixture();await f.model.connectSession();await f.model.openEditor()
  assert.equal(f.timers.size,1)
  for(let i=0;i<4;i++)await f.tick()
  const access=f.calls.filter(c=>c.path.endsWith('/editor-access'))
  assert.equal(access.length,5)
  assert.ok(access.every(c=>c.method==='POST'&&c.body.session_id===session))
  assert.ok([...f.timers.values()].every(t=>t.ms>0&&t.ms<60000))
  assert.ok(!f.calls.some(c=>/collections|submission-permits|change-request/.test(c.path)))
  f.model.dispose()
})
for(const [name,status,code,message] of [
  ['権限失効',403,'REVIEW_FORBIDDEN','担当・チーム所属・操作権限を確認してください。'],
  ['ログイン失効',401,'AUTHENTICATION_REQUIRED','ログインし直してください。'],
  ['サービス障害',503,'REVIEW_SERVICE_UNAVAILABLE','変更管理の検証基盤が未接続、または利用できません。'],
]) {
  test(name+'では接続案内を停止し自動再試行しない',async()=>{
    const f=fixture();await f.model.connectSession();f.fail({status,code})
    await f.model.openEditor()
    assert.equal(f.state.error,message)
    assert.equal(f.state.editorUrl,null);assert.equal(f.timers.size,0)
    f.fail(null);await f.model.openEditor();f.fail({status,code})
    await f.tick()
    assert.equal(f.timers.size,0);assert.equal(f.state.editorUrl,null)
    assert.equal(f.state.sessionConnected,false);assert.ok(f.state.error.startsWith(message))
    assert.equal(f.calls.filter(c=>c.path.endsWith('/editing-sessions')).length,1)
  })
}
test('破棄・タスク切替後は古い接続を更新しない',async()=>{
  const f=fixture();await f.model.connectSession();await f.model.openEditor()
  f.model.dispose();assert.equal(f.timers.size,0);assert.equal(f.state.editorUrl,null)
})
test('実際のTask切替で更新予約を破棄する',async()=>{
  const f=fixture();await f.model.connectSession();await f.model.openEditor()
  await f.model.selectTask(null)
  assert.equal(f.timers.size,0);assert.equal(f.state.editorUrl,null)
})
test('更新応答待ち中に破棄された場合はリンクと予約を復活させない',async()=>{
  const f=fixture();await f.model.connectSession();await f.model.openEditor()
  let resolve;f.wait(new Promise(r=>{resolve=r}))
  const pending=f.tick();f.model.dispose();resolve();await pending
  assert.equal(f.timers.size,0);assert.equal(f.state.editorUrl,null)
})
test('読取りのloadingだけで更新予約を失わない',async()=>{
  const f=fixture();await f.model.connectSession();await f.model.openEditor()
  f.state.loading=true;await f.tick()
  assert.equal(f.timers.size,1);assert.ok(f.state.editorUrl);f.model.dispose()
})
test('新しいセッション認証時は古い接続更新とリンクを停止する',async()=>{
  const f=fixture();await f.model.connectSession();await f.model.openEditor()
  await f.model.connectSession();assert.equal(f.timers.size,0);assert.equal(f.state.editorUrl,null)
})
for(const [name,reply] of [['期限切れ',{url:'/code-server/'+workspace+'/',expires_at:'2020-01-01T00:00:00Z'}],['別領域',{url:'/code-server/other/',expires_at:'2099-01-01T00:00:00Z'}]]) {
  test(name+'の更新応答を採用しない',async()=>{
    const f=fixture();await f.model.connectSession();await f.model.openEditor();f.reply(reply)
    await f.tick();assert.equal(f.timers.size,0);assert.equal(f.state.editorUrl,null)
  })
}
