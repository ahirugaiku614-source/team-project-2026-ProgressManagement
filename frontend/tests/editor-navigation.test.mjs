import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { buildCodeSharingEditorRoute, pickEditorTargetTask, prepareHomeEditor, homeEditorChoices } from '../src/services/editorNavigation.mjs'
import { createWorkflow } from '../src/code-sharing/workflow.mjs'

test('buildCodeSharingEditorRoute: nearestTaskがあれば対象チーム・プロジェクト・タスクを引き渡す', () => {
  const nearest = { id: 12, teamId: 3, project_id: 7, status: 'IN_PROGRESS', due_date: '2026-12-10' }
  const route = buildCodeSharingEditorRoute([nearest], nearest)
  assert.deepEqual(route, {
    name: 'CodeSharing',
    query: { team: '3', project: '7', task: '12', intent: 'editor' },
  })
})

test('buildCodeSharingEditorRoute: nearestTaskがnullでもプロジェクト設定済みの未完了タスクを優先選択する', () => {
  const doneTask = { id: 5, teamId: 2, project_id: 4, status: 'DONE' }
  const activeTask = { id: 8, teamId: 2, project_id: 4, status: 'TODO' }
  assert.equal(pickEditorTargetTask([doneTask, activeTask], null)?.id, 8)
  assert.deepEqual(buildCodeSharingEditorRoute([doneTask, activeTask], null), {
    name: 'CodeSharing',
    query: { team: '2', project: '4', task: '8', intent: 'editor' },
  })
})

test('buildCodeSharingEditorRoute: プロジェクト未設定や担当タスクなしでもCodeSharingの選択画面へ誘導し、/Editorやcode-server直リンクにしない', () => {
  assert.deepEqual(buildCodeSharingEditorRoute([{ id: 1, teamId: 9, project_id: null }], null), {
    name: 'CodeSharing',
    query: { team: '9', intent: 'editor' },
  })
  assert.deepEqual(buildCodeSharingEditorRoute([], null), {
    name: 'CodeSharing',
    query: { intent: 'editor' },
  })
})

function setupWorkflowWithState({ basis = null, env, tasks = [{ id: 10, assignee_id: 1, title: 'Task 10' }] }) {
  const calls = []
  const request = async (path, options = {}) => {
    calls.push({ method: options.method || 'GET', path, body: options.body || null })
    if (path === '/api/me') return { id: 1, name: 'Member A' }
    if (path === '/api/teams') return [{ id: 2, name: 'Team A' }]
    if (path === '/api/teams/2/projects') return [{ id: 5, name: 'Proj A' }]
    if (path === '/api/teams/2/tasks') return tasks
    if (path === '/api/teams/2/members') return [{ user_id: 1 }]
    if (path.startsWith('/api/teams/2/projects/5/change-requests')) return []
    if (path.endsWith('/work-bases/current')) return { basis }
    if (path.endsWith('/work-bases/environment')) {
      if ((options.method || 'GET') === 'POST') {
        basis = { id: '11111111-1111-4111-8111-111111111111', state: 'ACTIVE', workspace_id: '22222222-2222-4222-8222-222222222222' }
        env = {
          state: 'CONFIGURED',
          prepare_enabled: true,
          provisioning_enabled: true,
          provisioning_state: 'READY',
          auto_connect_ready: true,
          editor_path: '/code-server/22222222-2222-4222-8222-222222222222/',
        }
        return { ...env, state: 'CONFIRMED', basis_id: basis.id }
      }
      return env
    }
    if (path.endsWith('/editing-sessions')) {
      return { session_id: '33333333-3333-4333-8333-333333333333', expires_at: new Date(Date.now() + 60000).toISOString() }
    }
    if (path.endsWith('/editor-access')) {
      return { url: '/code-server/22222222-2222-4222-8222-222222222222/', expires_at: new Date(Date.now() + 60000).toISOString() }
    }
    throw new Error(`Unexpected call: ${path}`)
  }
  const store = new Map()
  const model = createWorkflow({
    request,
    storage: {
      getItem: (k) => store.get(k) ?? null,
      setItem: (k, v) => store.set(k, v),
      removeItem: (k) => store.delete(k),
    },
    makeId: () => '44444444-4444-4444-8444-444444444444',
    scheduleEditorLease: () => 1,
    cancelEditorLease: () => {},
  })
  return { model, calls }
}

const homeTask = { id: 10, teamId: 2, project_id: 5, assignee_id: 1, status: 'TODO' }
test('Homeの連打で準備が重複せず、認可後に開いたタブへ遷移する', async () => {
  const home = fs.readFileSync(new URL('../src/components/Home.vue', import.meta.url), 'utf8')
  const code = home.slice(home.indexOf('async function goToEditor()'), home.indexOf('// ログアウト機能'))
  let complete, prepares = 0, tabs = 0
  const targetUrl = '/code-server/22222222-2222-4222-8222-222222222222/'
  const tab = { closed: false, document: { body: {} }, location: { replace: url => { tab.url = url } } }
  const scope = vm.createContext({
    editorBusy: { value: false }, editorModel: null, editorWindow: null, editorUser: null,
    taskLoading: { value: false }, editorTarget: { value: homeTask }, editorNotice: { value: '' },
    auth: { currentUser: {} }, window: { open: () => { tabs++; return tab } },
    passwordSetup: { value: { ensure: async () => true } },
    createBrowserWorkflow: () => ({ state: {}, dispose() {} }),
    prepareHomeEditor: () => { prepares++; return new Promise(resolve => { complete = resolve }) },
  })
  vm.runInContext(code, scope)
  const first = scope.goToEditor()
  await scope.goToEditor()
  assert.equal(tabs, 1)
  assert.equal(prepares, 1)
  assert.equal(tab.opener, null)
  complete(targetUrl)
  await first
  assert.equal(tab.url, targetUrl)
  assert.equal(scope.editorBusy.value, false)
})
test('Homeは期限優先を維持し、同期限と期限なしの曖昧な候補を返す', () => {
  const first = { ...homeTask, due_date: '2026-12-13' }
  const same = { ...first, id: 20 }
  assert.deepEqual(homeEditorChoices([first, same, homeTask], first), [first, same])
  assert.deepEqual(homeEditorChoices([homeTask, { ...homeTask, id: 20 }], null).map(t => t.id), [10, 20])
  assert.deepEqual(homeEditorChoices([], null), [])
})
for (const ready of [false, true]) {
  test('Homeから対象タスクのEditorへ直接接続 ready=' + ready, async () => {
    const { model, calls } = setupWorkflowWithState({ tasks: [homeTask],
      basis: ready ? { id: '11111111-1111-4111-8111-111111111111', state: 'ACTIVE', workspace_id: '22222222-2222-4222-8222-222222222222' } : null,
      env: { prepare_enabled: true, provisioning_enabled: true, provisioning_state: ready ? 'READY' : 'NOT_PROVISIONED', auto_connect_ready: ready } })
    assert.equal(await prepareHomeEditor(model, homeTask, () => true), '/code-server/22222222-2222-4222-8222-222222222222/')
    assert.equal(calls.filter(c => c.method === 'POST' && c.path.endsWith('/work-bases/environment')).length, ready ? 0 : 1)
    assert.equal(calls.some(c => c.path.includes('change-requests')), false)
    model.dispose()
  })
}
test('Homeで対象変更・担当不一致・プロジェクト不一致なら準備を送信しない', async () => {
  for (const [task, current] of [[homeTask, false], [{ ...homeTask, assignee_id: 9 }, true], [{ ...homeTask, project_id: 7 }, true]]) {
    const { model, calls } = setupWorkflowWithState({ tasks: [task], env: {} })
    assert.equal(await prepareHomeEditor(model, homeTask, () => current), undefined)
    assert.equal(calls.some(c => c.method === 'POST'), false)
    model.dispose()
  }
})

test('ensureEditorConnection: 未準備タスクでは作業環境準備・自動配備・自動接続まで進む', async () => {
  const { model, calls } = setupWorkflowWithState({
    basis: null,
    env: {
      state: 'CONFIGURED',
      prepare_enabled: true,
      provisioning_enabled: true,
      provisioning_state: 'NOT_PROVISIONED',
      auto_connect_ready: false,
    },
  })
  await model.bootstrap()
  await model.selectTeam(2)
  await model.selectProject(5)
  await model.selectTask(10)
  await model.ensureEditorConnection()
  assert.equal(model.state.basis?.state, 'ACTIVE')
  assert.equal(model.state.editorUrl, '/code-server/22222222-2222-4222-8222-222222222222/')
  assert.ok(calls.some((c) => c.method === 'POST' && c.path.endsWith('/work-bases/environment')))
  assert.ok(calls.some((c) => c.method === 'POST' && c.path.endsWith('/editor-access')))
  model.dispose()
})

test('ensureEditorConnection: 既にREADYな作業環境がある場合は再配備せずcode-server接続準備だけ行う', async () => {
  const { model, calls } = setupWorkflowWithState({
    basis: { id: '11111111-1111-4111-8111-111111111111', state: 'ACTIVE', workspace_id: '22222222-2222-4222-8222-222222222222' },
    env: {
      state: 'CONFIGURED',
      prepare_enabled: true,
      provisioning_enabled: true,
      provisioning_state: 'READY',
      auto_connect_ready: true,
      editor_path: '/code-server/22222222-2222-4222-8222-222222222222/',
    },
  })
  await model.bootstrap()
  await model.selectTeam(2)
  await model.selectProject(5)
  await model.selectTask(10)
  await model.ensureEditorConnection()
  assert.equal(model.state.editorUrl, '/code-server/22222222-2222-4222-8222-222222222222/')
  assert.equal(calls.some((c) => c.method === 'POST' && c.path.endsWith('/work-bases/environment')), false)
  assert.ok(calls.some((c) => c.method === 'POST' && c.path.endsWith('/editor-access')))
  model.dispose()
})

test('ensureEditorConnection: 配備上限エラー時は再配備をループせずエラー説明を表示し、未選択・権限外タスクでは何もしない', async () => {
  const { model } = setupWorkflowWithState({
    basis: { id: '11111111-1111-4111-8111-111111111111', state: 'ACTIVE', workspace_id: '22222222-2222-4222-8222-222222222222' },
    env: {
      state: 'CONFIGURED',
      prepare_enabled: true,
      provisioning_enabled: true,
      provisioning_state: 'FAILED',
      provisioning_reason: 'PROVISIONING_CAPACITY_EXCEEDED',
      auto_connect_ready: false,
    },
  })
  await model.bootstrap()
  await model.selectTeam(2)
  await model.selectProject(5)
  await model.selectTask(10)
  await model.ensureEditorConnection()
  assert.match(model.state.error, /同時配備上限/)
  assert.equal(model.state.editorUrl, null)

  // 権限外タスク（selectTask で拒否され taskId が null になる）では自動接続を実行しない
  await model.selectTask(999)
  assert.equal(model.state.taskId, null)
  await model.ensureEditorConnection()
  assert.equal(model.state.editorUrl, null)
  model.dispose()
})

test('pickEditorTargetTask / buildCodeSharingEditorRoute: DONEタスクのみの場合は自動選択せず手動選択画面へ誘導する', () => {
  const doneTask = { id: 5, teamId: 2, project_id: 4, status: 'DONE', due_date: '2026-12-01' }
  assert.equal(pickEditorTargetTask([doneTask], doneTask), null)
  assert.equal(pickEditorTargetTask([doneTask], null), null)
  assert.deepEqual(buildCodeSharingEditorRoute([doneTask], doneTask), {
    name: 'CodeSharing',
    query: { team: '2', intent: 'editor' },
  })
})

test('CodeSharing.vue: route.query.intentのみ変更時もapplyRouteが発火し、選択済みタスクへ自動接続できる', async () => {
  const vuePath = fileURLToPath(new URL('../src/components/CodeSharing.vue', import.meta.url))
  const source = fs.readFileSync(vuePath, 'utf8')
  assert.match(source, /watch\(\(\)\s*=>\s*\[route\.query\.team,\s*route\.query\.project,\s*route\.query\.task,\s*route\.query\.intent\],\s*applyRoute\)/)

  const { model, calls } = setupWorkflowWithState({
    basis: null,
    env: {
      state: 'CONFIGURED',
      prepare_enabled: true,
      provisioning_enabled: true,
      provisioning_state: 'NOT_PROVISIONED',
      auto_connect_ready: false,
    },
  })
  await model.bootstrap()
  await model.selectTeam(2)
  await model.selectProject(5)
  await model.selectTask(10)
  const beforeCount = calls.length
  await model.ensureEditorConnection()
  assert.equal(model.state.editorUrl, '/code-server/22222222-2222-4222-8222-222222222222/')
  const afterCalls = calls.slice(beforeCount)
  assert.ok(afterCalls.some((c) => c.method === 'POST' && c.path.endsWith('/work-bases/environment')))
  assert.ok(afterCalls.some((c) => c.method === 'POST' && c.path.endsWith('/editor-access')))
  model.dispose()
})
