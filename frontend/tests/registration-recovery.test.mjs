
import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFile } from 'node:fs/promises'

const user = { uid: 'p1-test-user-a' }
const otherUser = { uid: 'p1-test-user-b' }

const storage = new Map()

const localStorage = {
  getItem(key) {
    return storage.has(key) ? storage.get(key) : null
  },

  setItem(key, value) {
    storage.set(key, String(value))
  },

  removeItem(key) {
    storage.delete(key)
  }
}

const context = vm.createContext({
  localStorage,
  window: {
    location: {
      origin: 'http://localhost:5175'
    }
  },
  console
})

const firebaseModule = new vm.SyntheticModule(
  ['auth'],
  function () {
    this.setExport('auth', {
      currentUser: user
    })
  },
  { context }
)

const apiModule = new vm.SyntheticModule(
  ['API_BASE_URL', 'apiRequest'],
  function () {
    this.setExport('API_BASE_URL', '')

    this.setExport('apiRequest', async () => {
      throw new Error('API must not be called')
    })
  },
  { context }
)

const source = await readFile(
  new URL('../src/services/projectSetup.js', import.meta.url),
  'utf8'
)

const module = new vm.SourceTextModule(source, {
  context
})

await module.link(async (specifier) => {
  if (specifier === '../firebase') {
    return firebaseModule
  }

  if (specifier === './api') {
    return apiModule
  }

  throw new Error(`Unexpected import: ${specifier}`)
})

await module.evaluate()

const {
  inspectRegistration,
  registrationStorageKey,
  hasPendingRegistration,
  hasPendingInitialRegistration
} = module.namespace

const key = registrationStorageKey(user)

function validOperation() {
  return {
    mode: 'create',
    initialRegistration: true,

    teamKey: '11111111-1111-4111-8111-111111111111',
    projectKey: '22222222-2222-4222-8222-222222222222',

    teamId: null,
    teamName: 'P1-Test-Team',
    teamDescription: 'Test team',

    projectName: 'P1-Test-Project',
    projectDescription: 'Test project'
  }
}

function checkRecord(raw, expectedStatus) {
  storage.clear()
  storage.set(key, raw)

  const result = inspectRegistration(user)

  assert.equal(result.status, expectedStatus)

  // 元の登録情報が変更・削除されていないこと
  assert.equal(storage.get(key), raw)

  return result
}

test('01: No saved registration', () => {
  storage.clear()

  assert.equal(
    inspectRegistration(user).status,
    'none'
  )
})

test('02: Valid initial registration', () => {
  const operation = validOperation()

  const result = checkRecord(
    JSON.stringify(operation),
    'valid'
  )

  assert.equal(
    result.operation.projectKey,
    operation.projectKey
  )

  assert.equal(hasPendingRegistration(user), true)
  assert.equal(hasPendingInitialRegistration(user), true)
})

test('03: Valid additional registration', () => {
  const operation = validOperation()
  operation.initialRegistration = false

  checkRecord(JSON.stringify(operation), 'valid')

  assert.equal(hasPendingRegistration(user), true)
  assert.equal(hasPendingInitialRegistration(user), false)
})

test('04: Legacy registration without initialRegistration', () => {
  const operation = validOperation()
  delete operation.initialRegistration

  const result = checkRecord(
    JSON.stringify(operation),
    'valid'
  )

  assert.equal(result.isLegacy, true)

  assert.equal(
    result.operation.projectKey,
    operation.projectKey
  )

  assert.equal(
    result.operation.teamKey,
    operation.teamKey
  )
})

test('05: Invalid JSON', () => {
  checkRecord('{"mode":', 'invalid')
})

test('06: Empty saved record', () => {
  checkRecord('', 'invalid')
})

test('07: JSON null', () => {
  checkRecord('null', 'invalid')
})

test('08: JSON array', () => {
  checkRecord('[]', 'invalid')
})

test('09: Invalid project request key', () => {
  const operation = validOperation()
  operation.projectKey = 'broken-project-key'

  checkRecord(JSON.stringify(operation), 'invalid')

  assert.equal(hasPendingInitialRegistration(user), false)
})

test('10: Invalid team request key', () => {
  const operation = validOperation()
  operation.teamKey = 'broken-team-key'

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('11: Missing project request key', () => {
  const operation = validOperation()
  delete operation.projectKey

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('12: Missing team request key', () => {
  const operation = validOperation()
  delete operation.teamKey

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('13: Missing project name', () => {
  const operation = validOperation()
  delete operation.projectName

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('14: Missing team name', () => {
  const operation = validOperation()
  delete operation.teamName

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('15: Missing project description', () => {
  const operation = validOperation()
  delete operation.projectDescription

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('16: Invalid initialRegistration type', () => {
  const operation = validOperation()
  operation.initialRegistration = 'true'

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('17: Invalid registration mode', () => {
  const operation = validOperation()
  operation.mode = 'unknown'

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('18: Invalid team ID', () => {
  const operation = validOperation()
  operation.teamId = -1

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('19: Valid join registration', () => {
  const operation = validOperation()

  operation.mode = 'join'
  operation.teamId = 10

  checkRecord(JSON.stringify(operation), 'valid')
})

test('20: Join registration without team ID', () => {
  const operation = validOperation()

  operation.mode = 'join'
  operation.teamId = null

  checkRecord(JSON.stringify(operation), 'invalid')
})

test('21: Account isolation', () => {
  const operation = validOperation()
  operation.projectKey = 'broken-project-key'

  const raw = JSON.stringify(operation)

  checkRecord(raw, 'invalid')

  assert.notEqual(
    registrationStorageKey(user),
    registrationStorageKey(otherUser)
  )

  assert.equal(
    inspectRegistration(otherUser).status,
    'none'
  )

  assert.equal(storage.get(key), raw)
})

test('22: localStorage read failure', () => {
  const originalGetItem = localStorage.getItem

  try {
    localStorage.getItem = () => {
      throw new Error('Storage unavailable')
    }

    assert.equal(
      inspectRegistration(user).status,
      'unavailable'
    )
  } finally {
    localStorage.getItem = originalGetItem
  }
})
