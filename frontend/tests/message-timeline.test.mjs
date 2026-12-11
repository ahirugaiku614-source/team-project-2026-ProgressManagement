import test from 'node:test'
import assert from 'node:assert/strict'
import {messageTimeline} from '../src/services/messageTimeline.mjs'

test('送信応答・過去ページは次の取得カーソルを進めず、取得結果はID順で重複しない', () => {
  const t = messageTimeline()
  assert.equal(t.query(), '?limit=50')
  t.merge([{id: 10}], true)
  t.merge([{id: 12}])
  assert.equal(t.query(), '?after_id=10&limit=100')
  const rows = t.merge([{id: 11}, {id: 12}], true)
  assert.deepEqual(rows.map(x => x.id), [10,11,12])
  t.merge([{id: 9}, {id: 10}])
  assert.equal(t.query(), '?after_id=12&limit=100')
})

test('初回0件の次はafter_id=0から取得し、新会話に旧カーソルを持ち越さない', () => {
  const t = messageTimeline()
  t.merge([], true)
  assert.equal(t.query(), '?after_id=0&limit=100')
  assert.equal(messageTimeline().query(), '?limit=50')
})
