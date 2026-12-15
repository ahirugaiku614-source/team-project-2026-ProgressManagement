import test from 'node:test'
import assert from 'node:assert/strict'
import { createWorkflow, initialState, provisioningStatusLabel } from '../src/code-sharing/workflow.mjs'

test('休止中の再開可否を明示し、枠を自動取得しない', async () => {
  const state = Object.assign(initialState(), {teamId: 1, projectId: 1, taskId: 1, membership: true,
    basis: {state: 'ACTIVE'}, environment: {editor_availability: 'SUSPENDED', provisioning_enabled: true}})
  const calls = []
  const workflow = createWorkflow({state, request: async path => calls.push(path)})
  for (const available of [false, true]) {
    state.environment.resume_capacity = available
    assert.match(provisioningStatusLabel(state), available ? /再開可能/ : /空き枠不足/)
    await workflow.ensureEditorConnection()
    await workflow.reprovisionEnvironment()
  }
  assert.deepEqual(calls, [])
})

test('休止・再開の表示中は既存リンクを閉じ、編集や再配備を要求しない', async () => {
  const state = Object.assign(initialState(), {
    teamId: 1, projectId: 2, taskId: 3, membership: true,
    basis: { id: '11111111-1111-4111-8111-111111111111', state: 'ACTIVE' },
    editorUrl: '/old-editor/', sessionConnected: true,
  })
  const calls = []
  let availability
  const workflow = createWorkflow({
    state,
    request: async (path, options) => {
      calls.push({ path, method: options?.method ?? 'GET' })
      return { editor_availability: availability, provisioning_state: 'READY',
        provisioning_enabled: true, auto_connect_ready: availability == null }
    },
  })
  for (const [value, label] of [
    ['SUSPENDING', '休止処理中'], ['SUSPENDED', '休止中'], ['RESUMING', '再開処理中'],
  ]) {
    availability = value
    await workflow.refreshEnvironment()
    assert.equal(provisioningStatusLabel(state), label)
    assert.equal(state.editorUrl, null)
    assert.equal(state.sessionConnected, false)
    await workflow.connectSession()
    await workflow.openEditor()
    await workflow.ensureEditorConnection()
    await workflow.reprovisionEnvironment()
    await workflow.prepareEnvironment(true)
  }
  availability = null
  await workflow.refreshEnvironment()
  assert.equal(provisioningStatusLabel(state), '接続可能')
  assert.equal(state.editorUrl, null)
  assert.equal(calls.length, 4)
  assert.ok(calls.every(call => call.method === 'GET' && call.path.endsWith('/environment')))
})
