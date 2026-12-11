import test from 'node:test'
import assert from 'node:assert/strict'
import { createWorkflow, initialState, provisioningStatusLabel } from '../src/code-sharing/workflow.mjs'

const B1 = '11111111-1111-4111-8111-111111111111'
const W1 = '22222222-2222-4222-8222-222222222222'
const S1 = '33333333-3333-4333-8333-333333333333'
const B2 = '44444444-4444-4444-8444-444444444444'
const W2 = '55555555-5555-4555-8555-555555555555'
const S2 = '66666666-6666-4666-8666-666666666666'

function makeStorage() {
  const map = new Map()
  return {
    getItem: k => map.get(k) ?? null,
    setItem: (k, v) => map.set(k, v),
    removeItem: k => map.delete(k),
  }
}

test('期限切れの編集セッションでは最新版要求も新しい準備記録も作らない', async () => {
  let clock = Date.parse('2026-12-11T00:00:00Z'), preparationWrites = 0
  const state = initialState(), storage = makeStorage()
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1,
    basis: { id: B1, workspace_id: W1, state: 'ACTIVE' } })
  const request = async (path, options = {}) => {
    if (path.endsWith('/editing-sessions')) return { session_id: S1, expires_at: new Date(clock + 1000).toISOString() }
    if (path.endsWith('/work-bases/environment') && options.method === 'POST') {
      preparationWrites++; throw new Error('期限切れ要求を送らない')
    }
    throw new Error('予期しないAPI')
  }
  const model = createWorkflow({ request, state, storage, now: () => clock, makeId: () => B2 })
  await model.connectSession(); clock += 2000
  await model.prepareEnvironment(true)
  assert.equal(preparationWrites, 0)
  assert.equal(storage.getItem('changes:v1:1:1:1:1:environment'), null)
  assert.equal(state.sessionConnected, false)
  assert.match(state.error, /編集セッション/)
  model.dispose()
})

test('期限切れ拒否でも過去の結果不明な準備記録を保持する', async () => {
  let clock = Date.parse('2026-12-11T00:00:00Z')
  const state = initialState(), storage = makeStorage(), key = 'changes:v1:1:1:1:1:environment'
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1,
    basis: { id: B1, workspace_id: W1, state: 'ACTIVE' } })
  const old = JSON.stringify({ request_id: B2, previous_basis_id: B1 }); storage.setItem(key, old)
  const model = createWorkflow({ state, storage, now: () => clock, request: async path => {
    assert.ok(path.endsWith('/editing-sessions'))
    return { session_id: S1, expires_at: new Date(clock + 1000).toISOString() }
  } })
  await model.connectSession(); clock += 2000; await model.prepareEnvironment(true)
  assert.equal(storage.getItem(key), old)
  model.dispose()
})

test('期限切れの編集セッションでは許可発行も収集要求も記録も開始しない', async () => {
  let clock = Date.parse('2026-12-11T00:00:00Z'), unsafeCalls = 0
  const state = initialState(), storage = makeStorage()
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1,
    basis: { id: B1, workspace_id: W1, state: 'ACTIVE' } })
  const model = createWorkflow({ state, storage, now: () => clock, request: async path => {
    if (path.endsWith('/editing-sessions')) return { session_id: S1, expires_at: new Date(clock + 1000).toISOString() }
    unsafeCalls++; throw new Error('期限切れの変更操作は禁止')
  } })
  await model.connectSession(); clock += 2000; await model.collect()
  assert.equal(unsafeCalls, 0); assert.equal(storage.getItem('changes:v1:1:1:1:1'), null)
  assert.equal(state.sessionConnected, false)
  model.dispose()
})

test('配備の120秒照会終了後も読取りで再確認でき、POSTを再送しない', async () => {
  const state = initialState()
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1,
    basis: { id: B1, workspace_id: W1, state: 'ACTIVE' } })
  let ready = false, reads = 0, writes = 0, waits = 0
  const request = async (path, options = {}) => {
    if (options.method && options.method !== 'GET') { writes++; throw new Error('再送は禁止') }
    if (path.endsWith('/work-bases/current')) return { basis: state.basis }
    if (path.endsWith('/work-bases/environment')) {
      reads++
      return { provisioning_enabled: true, provisioning_state: ready ? 'READY' : 'PROVISIONING',
        auto_connect_ready: ready, provisioning_reason: null }
    }
    throw new Error('予期しないAPI')
  }
  const model = createWorkflow({ request, state, storage: makeStorage() })
  await model.refreshWork()
  // 実時間だけを進める。認可・HTTP期限・製品の照会回数は変更しない。
  const original = globalThis.setTimeout
  globalThis.setTimeout = (fn, ms, ...args) => {
    if (ms === 3000) { waits++; queueMicrotask(() => fn(...args)); return {} }
    return original(fn, ms, ...args)
  }
  try { await model.ensureEditorConnection() }
  finally { globalThis.setTimeout = original }
  assert.equal(waits, 40)
  assert.equal(state.environment.provisioning_state, 'PROVISIONING')
  assert.equal(writes, 0)
  ready = true
  await model.refreshWork()
  assert.equal(state.environment.provisioning_state, 'READY')
  assert.equal(reads, 42)
  assert.equal(writes, 0)
  model.dispose()
})

test('provisioningStatusLabelは準備中・接続可能・失敗・再確認を正しく表示する', () => {
  assert.equal(provisioningStatusLabel({ busy: true, operation: 'ENVIRONMENT', environment: null }), '準備中')
  assert.equal(provisioningStatusLabel({ busy: false, environment: { provisioning_state: 'PROVISIONING' } }), '準備中')
  assert.equal(provisioningStatusLabel({ busy: false, environment: { provisioning_state: 'READY', auto_connect_ready: true } }), '接続可能')
  assert.equal(provisioningStatusLabel({ busy: false, environment: { provisioning_state: 'FAILED' } }), '失敗')
  assert.equal(provisioningStatusLabel({ busy: false, environment: { provisioning_state: 'NOT_PROVISIONED' } }), '再確認')
  assert.equal(provisioningStatusLabel({ busy: false, environment: { provisioning_state: 'PROVISIONING', provisioning_reason: 'PROVISIONING_RESULT_UNKNOWN' } }), '結果を確認中')
})

test('Phase 3: prepareEnvironment後にauto_connect_readyなら自動で編集セッションとcode-server接続を確立する', async () => {
  const clock = Date.parse('2026-12-06T00:00:00Z')
  const timers = new Map()
  let currentBasis = null
  let envState = {
    state: 'CONFIGURED', launch_enabled: true, prepare_enabled: true,
    session_verification_available: true, provisioning_enabled: true,
    provisioning_state: 'NOT_PROVISIONED', auto_connect_ready: false, editor_path: null,
  }
  const request = async (path, options = {}) => {
    if (path.endsWith('/work-bases/current')) return { basis: currentBasis }
    if (path.endsWith('/work-bases/environment') && !options.method) return envState
    if (path.endsWith('/work-bases/environment') && options.method === 'POST') {
      currentBasis = { id: B1, workspace_id: W1, state: 'ACTIVE', started_at: '2026-12-06T00:00:00Z', base_version: 'a'.repeat(40) }
      envState = {
        ...envState, provisioning_state: 'READY', auto_connect_ready: true,
        editor_path: `/code-server/${W1}/`,
      }
      return { request_id: options.body.request_id, state: 'CONFIRMED', basis_id: B1, provisioning_state: 'READY', auto_connect_ready: true }
    }
    if (path.endsWith(`/work-bases/${B1}/editing-sessions`)) {
      return { session_id: S1, expires_at: new Date(clock + 600000).toISOString() }
    }
    if (path.endsWith(`/work-bases/${B1}/editor-access`)) {
      return { url: `/code-server/${W1}/`, expires_at: new Date(clock + 60000).toISOString() }
    }
    throw new Error('Unexpected request: ' + path)
  }
  const state = initialState()
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1 })
  const model = createWorkflow({
    request, state, storage: makeStorage(), now: () => clock,
    scheduleEditorLease: (fn, ms) => { const id = {}; timers.set(id, { fn, ms }); return id },
    cancelEditorLease: id => timers.delete(id),
  })
  await model.prepareEnvironment(false)
  assert.equal(state.basis.id, B1)
  assert.equal(state.sessionConnected, true)
  assert.equal(state.editorUrl, `/code-server/${W1}/`)
  assert.equal(timers.size, 1)
  model.dispose()
})

test('Phase 3: 自動配備がFAILEDなら接続リンクを作らず、reprovisionEnvironmentで復旧・自動接続する', async () => {
  const clock = Date.parse('2026-12-06T00:00:00Z')
  const timers = new Map()
  let currentBasis = null
  let envState = {
    state: 'CONFIGURED', launch_enabled: true, prepare_enabled: true,
    session_verification_available: true, provisioning_enabled: true,
    provisioning_state: 'NOT_PROVISIONED', auto_connect_ready: false, editor_path: null,
  }
  const request = async (path, options = {}) => {
    if (path.endsWith('/work-bases/current')) return { basis: currentBasis }
    if (path.endsWith('/work-bases/environment') && !options.method) return envState
    if (path.endsWith('/work-bases/environment') && options.method === 'POST') {
      currentBasis = { id: B1, workspace_id: W1, state: 'ACTIVE' }
      envState = {
        ...envState, provisioning_state: 'FAILED', auto_connect_ready: false,
        editor_path: null, provisioning_reason: 'PROVISIONING_UNAVAILABLE',
      }
      return { request_id: options.body.request_id, state: 'CONFIRMED', basis_id: B1, provisioning_state: 'FAILED' }
    }
    if (path.endsWith(`/work-bases/${B1}/provision`) && options.method === 'POST') {
      envState = {
        ...envState, provisioning_state: 'READY', auto_connect_ready: true,
        editor_path: `/code-server/${W1}/`, provisioning_reason: null,
      }
      return { basis_id: B1, workspace_id: W1, provisioning_state: 'READY', auto_connect_ready: true }
    }
    if (path.endsWith(`/work-bases/${B1}/editing-sessions`)) {
      return { session_id: S1, expires_at: new Date(clock + 600000).toISOString() }
    }
    if (path.endsWith(`/work-bases/${B1}/editor-access`)) {
      return { url: `/code-server/${W1}/`, expires_at: new Date(clock + 60000).toISOString() }
    }
    throw new Error('Unexpected request: ' + path)
  }
  const state = initialState()
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1 })
  const model = createWorkflow({
    request, state, storage: makeStorage(), now: () => clock,
    scheduleEditorLease: (fn, ms) => { const id = {}; timers.set(id, { fn, ms }); return id },
    cancelEditorLease: id => timers.delete(id),
  })
  await model.prepareEnvironment(false)
  assert.equal(state.editorUrl, null)
  assert.equal(state.sessionConnected, false)
  assert.equal(provisioningStatusLabel(state), '失敗')

  await model.reprovisionEnvironment()
  assert.equal(state.sessionConnected, true)
  assert.equal(state.editorUrl, `/code-server/${W1}/`)
  assert.equal(provisioningStatusLabel(state), '接続可能')
  model.dispose()
})

test('Phase 4: 最新版取得で新世代環境を作成し、旧leaseを停止して新code-serverへ自動接続する', async () => {
  const clock = Date.parse('2026-12-06T00:00:00Z')
  const timers = new Map()
  let currentBasis = { id: B1, workspace_id: W1, state: 'ACTIVE' }
  let envState = {
    state: 'CONFIGURED', launch_enabled: true, prepare_enabled: true,
    session_verification_available: true, provisioning_enabled: true,
    provisioning_state: 'READY', auto_connect_ready: true, editor_path: `/code-server/${W1}/`,
  }
  const request = async (path, options = {}) => {
    if (path.endsWith('/work-bases/current')) return { basis: currentBasis }
    if (path.endsWith('/work-bases/environment') && !options.method) return envState
    if (path.endsWith('/work-bases/environment') && options.method === 'POST') {
      assert.equal(options.body.previous_basis_id, B1)
      assert.equal(options.body.session_id, S1)
      currentBasis = { id: B2, workspace_id: W2, state: 'ACTIVE' }
      envState = { ...envState, editor_path: `/code-server/${W2}/` }
      return { request_id: options.body.request_id, state: 'CONFIRMED', basis_id: B2, provisioning_state: 'READY', auto_connect_ready: true }
    }
    if (path.endsWith(`/work-bases/${B1}/editing-sessions`)) return { session_id: S1, expires_at: new Date(clock + 600000).toISOString() }
    if (path.endsWith(`/work-bases/${B1}/editor-access`)) return { url: `/code-server/${W1}/`, expires_at: new Date(clock + 60000).toISOString() }
    if (path.endsWith(`/work-bases/${B2}/editing-sessions`)) return { session_id: S2, expires_at: new Date(clock + 600000).toISOString() }
    if (path.endsWith(`/work-bases/${B2}/editor-access`)) return { url: `/code-server/${W2}/`, expires_at: new Date(clock + 60000).toISOString() }
    throw new Error('Unexpected request: ' + path)
  }
  const state = initialState()
  Object.assign(state, { me: { id: 1 }, membership: true, teamId: 1, projectId: 1, taskId: 1, basis: currentBasis, environment: envState })
  const model = createWorkflow({
    request, state, storage: makeStorage(), now: () => clock,
    scheduleEditorLease: (fn, ms) => { const id = {}; timers.set(id, { fn, ms }); return id },
    cancelEditorLease: id => timers.delete(id),
  })
  await model.connectSession()
  await model.openEditor()
  assert.equal(state.editorUrl, `/code-server/${W1}/`)
  const oldTimer = timers.keys().next().value

  await model.prepareEnvironment(true)
  assert.equal(timers.has(oldTimer), false)
  assert.equal(state.basis.id, B2)
  assert.equal(state.editorUrl, `/code-server/${W2}/`)
  assert.equal(timers.size, 1)
  model.dispose()
})
