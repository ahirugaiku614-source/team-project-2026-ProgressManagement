import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFile } from 'node:fs/promises'

test('taskApi.js は apiRequest 経由で相対 /api パスを呼び localhost:8000 を直書きしない', async () => {
  const source = await readFile(new URL('../src/services/taskApi.js', import.meta.url), 'utf8')
  assert.equal(source.includes('http://localhost:8000'), false)
  assert.match(source, /from ['"]\.\/api['"]/)

  const calls = []
  const context = vm.createContext({ URLSearchParams })
  const apiModule = new vm.SyntheticModule(
    ['apiRequest'],
    function () {
      this.setExport('apiRequest', async (path, options = {}) => {
        calls.push({ path, options })
        return { ok: true }
      })
    },
    { context }
  )

  const mod = new vm.SourceTextModule(source, {
    context,
    identifier: 'taskApi.js'
  })
  await mod.link(async (specifier) => {
    if (specifier === './api') return apiModule
    throw new Error(`Unexpected import: ${specifier}`)
  })
  await mod.evaluate()

  const {
    getCurrentUser,
    getTeams,
    getProjects,
    getMembers,
    getTasks,
    createTask,
    updateTask,
    deleteTask,
    filterMyTasks,
    calculateProgress
  } = mod.namespace

  await getCurrentUser()
  await getTeams()
  await getProjects(3)
  await getMembers(3)
  await getTasks(3)
  await getTasks(3, 9)
  await createTask(3, { title: 'Task 1' })
  await updateTask(3, 12, { status: 'DONE' })
  await deleteTask(3, 12)

  assert.deepEqual(
    calls.map((c) => [c.options.method || 'GET', c.path]),
    [
      ['GET', '/api/me'],
      ['GET', '/api/teams'],
      ['GET', '/api/teams/3/projects'],
      ['GET', '/api/teams/3/members'],
      ['GET', '/api/teams/3/tasks'],
      ['GET', '/api/teams/3/tasks?project_id=9'],
      ['POST', '/api/teams/3/tasks'],
      ['PUT', '/api/teams/3/tasks/12'],
      ['DELETE', '/api/teams/3/tasks/12']
    ]
  )

  const filtered = filterMyTasks(
    [
      { id: 1, assignee_id: 7 },
      { id: 2, assignee_id: 8 },
      { id: 3, assignee_id: 7 }
    ],
    7
  )
  assert.deepEqual(
    filtered.map((t) => t.id),
    [1, 3]
  )

  assert.equal(calculateProgress([]), 0)
  assert.equal(
    calculateProgress([{ status: 'DONE' }, { status: 'IN_PROGRESS' }, { status: 'TODO' }]),
    33
  )
})

test('schedule.vue と Home.vue が PR #22・PR #23 の導線とスケジュール導線を維持している', async () => {
  const scheduleVue = await readFile(new URL('../src/components/schedule.vue', import.meta.url), 'utf8')
  const homeVue = await readFile(new URL('../src/components/Home.vue', import.meta.url), 'utf8')

  assert.match(scheduleVue, /from ['"]\.\.\/services\/taskApi['"]/)
  assert.match(scheduleVue, /:to="\{\s*name:\s*'CodeSharing'\s*\}"/)
  assert.match(scheduleVue, /\.header-actions\s+a\.secondary/)

  assert.match(homeVue, /goToRegistration/)
  assert.match(homeVue, /goToCodeSharing/)
  assert.match(homeVue, /goToSchedule/)
  assert.match(homeVue, /my-task-panel/)
  assert.match(homeVue, /loadMyTasks/)
})
