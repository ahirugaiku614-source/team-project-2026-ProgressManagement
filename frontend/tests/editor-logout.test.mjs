import test from 'node:test'
import assert from 'node:assert/strict'
import { logoutWithEditorRevocation } from '../src/services/editorLogout.mjs'

test('編集接続の確定失効より先にFirebase logoutしない', async () => {
  const calls = []
  let release
  const waiting = new Promise(resolve => { release = resolve })
  const work = logoutWithEditorRevocation({ currentUid: () => 'test-A',
    revoke: async () => { calls.push('revoke'); await waiting; return { state: 'REVOKED' } },
    signOut: async () => { calls.push('signOut') } })
  assert.deepEqual(calls, ['revoke'])
  release(); await work
  assert.deepEqual(calls, ['revoke', 'signOut'])
})

for (const result of [null, {}, { state: 'UNKNOWN' }]) {
  test(`失効未確認ならlogout成功にしない ${JSON.stringify(result)}`, async () => {
    let called = false
    await assert.rejects(logoutWithEditorRevocation({ currentUid: () => 'test-A',
      revoke: async () => result, signOut: async () => { called = true } }))
    assert.equal(called, false)
  })
}
test('応答喪失なら成功扱いせず、無条件で再送しない', async () => {
  let calls = 0
  await assert.rejects(logoutWithEditorRevocation({ currentUid: () => 'test-A',
    revoke: async () => { calls++; throw new Error('synthetic disconnect') },
    signOut: async () => { assert.fail('must not sign out') } }))
  assert.equal(calls, 1)
})
test('失効待機中に本人が変わったら別アカウントをlogoutしない', async () => {
  let uid = 'test-A'
  await assert.rejects(logoutWithEditorRevocation({ currentUid: () => uid,
    revoke: async () => { uid = 'test-B'; return { state: 'REVOKED' } },
    signOut: async () => { assert.fail('must not sign out another account') } }))
})
test('未認証では失効要求を送らない', async () => {
  await assert.rejects(logoutWithEditorRevocation({ currentUid: () => null,
    revoke: async () => assert.fail('must not request'), signOut: async () => assert.fail() }))
})
