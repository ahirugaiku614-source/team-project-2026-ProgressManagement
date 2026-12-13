import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFileSync } from 'node:fs'

const component = name => readFileSync(new URL(`../src/components/${name}.vue`, import.meta.url), 'utf8')
const source = component('TeamLeaveDialog')
const script = source.split('<script setup>')[1].split('</script>')[0].replace(/^import .+$/gm, '')
const owner = { team_id: 2, team_name: '合成チーム', is_last: false, is_owner: true,
  successors: [{ user_id: 19, name: '後任候補' }] }
const last = { ...owner, is_last: true, successors: [] }

function dialog(getPreview, post) {
  const events = [], posted = []
  const api = async (path, options) => {
    if (path === '/api/teams/2/leave-preview') return getPreview()
    assert.equal(path, '/api/teams/2/leave')
    assert.equal(options.method, 'POST')
    const body = JSON.parse(options.body)
    posted.push(body)
    return post ? post(body) : { team_id: 2, deletion_pending: body.confirm_delete }
  }
  const scope = vm.createContext({
    defineProps: () => ({ teamId: 2, request: api }), defineEmits: () => (...args) => events.push(args),
    ref: value => ({ value }), computed: fn => ({ get value() { return fn() } }),
    onMounted() {}, crypto,
  })
  vm.runInContext(script + '\nthis.view = { preview, canSubmit, confirmed, successorId, error }', scope)
  return { scope, view: scope.view, events, posted }
}

test('一般メンバーは本人の脱退だけを要求し、キャンセルでは送信しない', async () => {
  const { scope, events, posted } = dialog(() => ({ ...owner, is_owner: false, successors: [] }))
  await scope.refresh()
  scope.cancel()
  assert.deepEqual(events, [['close']])
  assert.equal(posted.length, 0)
  await scope.submit()
  assert.equal(posted[0].confirm_delete, false)
  assert.equal(posted[0].successor_id, null)
  assert.equal(events[1][0], 'left')
})

test('後任が1人なら表示・自動選択し、複数なら明示選択を要求する', async () => {
  const { scope, view, posted } = dialog(() => owner)
  await scope.refresh()
  assert.equal(view.successorId.value, 19)
  assert.match(source, /\{\{ member.name \}\}/)
  await scope.submit()
  assert.equal(posted[0].successor_id, 19)
  const many = dialog(() => ({ ...owner, successors: [...owner.successors, { user_id: 20, name: '別の候補' }] }))
  await many.scope.refresh()
  await many.scope.submit()
  assert.equal(many.posted.length, 0)
  many.view.successorId.value = 20
  await many.scope.submit()
  assert.equal(many.posted[0].successor_id, 20)
})

test('競合後に最後の1人になった場合は警告を表示し、削除へ自動再送しない', async () => {
  let state = owner
  const d = dialog(() => state, body => {
    if (!body.confirm_delete) { state = last; throw Object.assign(Error(), { status: 409 }) }
    return { team_id: 2, deletion_pending: true }
  })
  await d.scope.refresh()
  await d.scope.submit()
  assert.equal(d.view.preview.value.is_last, true)
  assert.equal(d.view.confirmed.value, false)
  assert.match(source, /\{\{ preview.team_name \}\}.*最後のメンバー/)
  assert.match(source, /この操作は取り消せません/)
  await d.scope.submit()
  assert.equal(d.posted.length, 1)
  d.view.confirmed.value = true
  await d.scope.submit()
  assert.notEqual(d.posted[0].operation_id, d.posted[1].operation_id)
  assert.equal(d.posted[1].confirm_delete, true)
  assert.equal(d.posted[1].successor_id, null)
})

test('反映結果不明時は同じ操作IDと引継ぎ先で再試行し、処理中の二重送信を防ぐ', async () => {
  let rejectRequest
  const d = dialog(() => owner, () => new Promise((_, reject) => { rejectRequest = reject }))
  await d.scope.refresh()
  const first = d.scope.submit()
  await d.scope.submit()
  assert.equal(d.posted.length, 1)
  rejectRequest(Error('応答喪失'))
  await first
  const second = d.scope.submit()
  rejectRequest(Error('応答喪失'))
  await second
  assert.deepEqual(d.posted[0], d.posted[1])
})

test('別チームのプレビューで脱退操作を送信できない', async () => {
  const d = dialog(() => ({ ...last, team_id: 99 }))
  await d.scope.refresh()
  d.view.confirmed.value = true
  await d.scope.submit()
  assert.equal(d.posted.length, 0)
})

test('Homeは対象選択を解除して所属を再取得し、0件の場合だけ登録画面に戻す', async () => {
  const home = component('Home')
  const afterLeave = home.slice(home.indexOf('async function afterLeave('), home.indexOf('function getSavedSelection('))
  for (const remaining of [[], [{ id: 12 }]]) {
    const calls = []
    const ref = value => ({ value })
    const scope = vm.createContext({
      leaveTarget: ref({ id: 2, uid: 'fixture' }), auth: { currentUser: { uid: 'fixture' } },
      getSavedSelection: () => ({ team_id: 2 }), registrationStorageKey: () => 'fixture',
      localStorage: { removeItem: key => calls.push(key) }, editorModel: null, clearProjectStatusCache() {},
      editorChoice: ref('1'), editorNotice: ref(''), projectName: ref(''), memberNotice: ref(''),
      myTasks: ref([{ teamId: 2 }, { teamId: 12 }]), teamOptions: ref(remaining),
      loadTeamMembers: async () => { calls.push('teams'); return true }, loadMyTasks: async () => calls.push('tasks'),
      router: { replace: to => calls.push(to.name) },
    })
    vm.runInContext(afterLeave, scope)
    await scope.afterLeave({ team_id: 2, deletion_pending: true })
    assert.deepEqual(calls, ['fixture:selected-project', 'teams', remaining.length ? 'tasks' : 'ProjectRegister'])
    assert.equal(scope.myTasks.value.length, 1)
    assert.equal(scope.myTasks.value[0].teamId, 12)
  }
})
