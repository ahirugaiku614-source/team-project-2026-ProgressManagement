import test from 'node:test'
import assert from 'node:assert/strict'
import {createWorkflow,initialState} from '../src/code-sharing/workflow.mjs'
import {ApiError} from '../src/code-sharing/api.mjs'

test('実機入口で公開されているタスク用APIだけで作業状態を読み込める',async()=>{
  const calls=[],state=initialState(),id='11111111-1111-4111-8111-111111111111'
  Object.assign(state,{me:{id:1},membership:true,teamId:1,projectId:2,taskId:3})
  const root='/api/teams/1/projects/2/tasks/3/work-bases'
  const request=async(path,options={})=>{
    calls.push({path,method:options.method||'GET'})
    if(path===root+'/current')return {basis:{id,state:'ACTIVE'}}
    if(path===root+'/environment')return {state:'CONFIGURED',prepare_enabled:true}
    // native ASGIが持たない旧editor APIへの依存を、架空の成功応答で隠さない。
    throw new ApiError(404,'REVIEW_TARGET_NOT_FOUND')
  }
  const model=createWorkflow({state,request,storage:{getItem:()=>null,setItem(){},removeItem(){}}})
  await model.refreshWork()
  assert.equal(state.basis?.id,id)
  assert.equal(state.environment?.state,'CONFIGURED')
  assert.ok(calls.every(row=>row.method==='GET'&&!row.path.endsWith('/editor')))
  assert.equal(calls.length,2)
})

for (const status of [403, 503]) {
  test(`タスク環境APIが${status}なら基準を破棄し旧APIへ回避しない`, async () => {
    const state=initialState(),calls=[]
    Object.assign(state,{me:{id:7},membership:true,teamId:11,projectId:12,taskId:13,
      basis:{id:'11111111-1111-4111-8111-111111111111',state:'ACTIVE'},preview:{confirmation_id:'old'}})
    const root='/api/teams/11/projects/12/tasks/13/work-bases'
    const request=async(path,options={})=>{
      calls.push({path,method:options.method||'GET'})
      if(path===root+'/current')return {basis:state.basis}
      if(path===root+'/environment')throw new ApiError(status,status===403?'REVIEW_FORBIDDEN':'SERVICE_UNAVAILABLE')
      throw new Error('旧APIへのfallbackや変更操作は禁止')
    }
    const model=createWorkflow({state,request,storage:{getItem:()=>null,setItem(){},removeItem(){}}})
    await model.refreshWork()
    // 取得失敗を成功と表示しない。古い確認内容で提出を継続させない。
    assert.equal(state.basis,null)
    assert.equal(state.environment,null)
    assert.equal(state.preview,null)
    assert.ok(state.error)
    assert.equal(state.loading,false)
    assert.deepEqual(calls.map(row=>row.path).sort(),[root+'/current',root+'/environment'].sort())
    assert.ok(calls.every(row=>row.method==='GET'))
  })
}
