import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash, randomUUID } from 'node:crypto'
import { ApiError, createApi } from '../src/code-sharing/api.mjs'
import { createWorkflow, initialState } from '../src/code-sharing/workflow.mjs'
import { localOrigin, checkedFiles } from '../src/code-sharing/localFiles.mjs'

const old = randomUUID(), next = randomUUID(), session = randomUUID(), operation = randomUUID(), exported = randomUUID()
const file = (path, content) => ({ path, file: new File([content], path.split('/').at(-1)) })
const original = path => ({ path, content: '旧', sha256: createHash('sha256').update('旧').digest('hex') })
const selection = [file('src/index.html', '更新')]
function fixture({ confirm = () => true, failure, conflict = false, damaged = false } = {}) {
  const state = Object.assign(initialState(), { me: { id: 1 }, teamId: 2, projectId: 3, taskId: 4, membership: true,
    tasks: [{ id: 4, assignee_id: 1 }], environment: { provisioning_state: 'READY' }, basis: { id: old, state: 'ACTIVE' } })
  const calls = [], values = new Map()
  const storage = { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k) }
  const request = async (path, options) => {
    const body = options.body
    calls.push({ path, body })
    if (path.endsWith('/local-export')) return { export_id: exported, files: [original('src/index.html'), original('old.txt')] }
    if (path.endsWith('/local-preview')) {
      if (conflict) throw new ApiError(409, 'LOCAL_CONFLICT')
      const changes = body.files.map(f => ({ path: f.path, action: 'update' }))
      for (const name of body.deletions) changes.push({ path: name, action: 'delete' })
      if (damaged) changes.push({ path: 'old.txt', action: 'delete' })
      return { handoff_digest: 'a'.repeat(64), changes, diff: { truncated: false, files: changes.map(c =>
        ({ path: c.path, change: c.action === 'delete' ? 'D' : 'M', patch: '-旧\n+更新', binary: false, truncated: false })) } }
    }
    if (path.endsWith('/local-import')) {
      if (failure) throw failure
      return { state: 'CONFIRMED', request_id: operation, previous_basis_id: old, outcome: 'RECORDED', basis_id: next }
    }
    if (path.endsWith('/requests/' + operation)) return { state: 'UNKNOWN', outcome: 'UNKNOWN', request_id: operation }
    if (path.endsWith('/work-bases/current')) return { basis: { id: next, state: 'ACTIVE' } }
    if (path.endsWith('/work-bases/environment')) return { provisioning_state: 'READY' }
    throw new Error('未定義のAPI')
  }
  const model = createWorkflow({ state, request, storage, sessionSource: async () => session,
    allowLocalFiles: true, confirm, makeId: () => operation })
  return { model, state, calls, values }
}

test('同一localhost限定、通常API以外の送信先には接続しない', () => {
  assert.equal(localOrigin('https://localhost:28478', ''), true)
  assert.equal(localOrigin('http://127.0.0.1:5173', '/'), true)
  assert.equal(localOrigin('https://localhost:28478', 'https://else.invalid'), false)
  assert.equal(localOrigin('https://app.example.org', ''), false)
})

test('担当外は取得不可、対象APIは同一Originのみで転送先変更を拒否', async () => {
  const { model, state, calls } = fixture()
  state.tasks[0].assignee_id = 2
  await model.exportLocal()
  assert.equal(calls.length, 0)
  let sent
  const api = createApi({ getToken: async () => 'synthetic', fetchImpl: async (url, opts) => {
    sent = opts
    return new Response('{}')
  } })
  await api('/api/teams/2/projects/3/tasks/4/work-bases/environment/local-import', { method: 'POST', body: {} })
  assert.equal(sent.mode, 'same-origin')
  assert.equal(sent.redirect, 'error')
})

test('ファイル取得、選択した変更のみ確認、新環境取込。欠落削除・正式提出なし', async () => {
  const { model, state, calls, values } = fixture()
  await model.exportLocal()
  assert.equal(model.localContent('src/index.html'), '旧')
  await model.previewLocal(selection, [])
  assert.equal(state.localPreview[0].patch, '-旧\n+更新')
  await Promise.all([model.importLocal(), model.importLocal()])
  assert.equal(state.basis.id, next)
  assert.equal(state.localFiles, null)
  assert.equal(values.size, 0)
  assert.deepEqual(calls.filter(c => c.body).map(c => c.path.split('/').at(-1)), ['local-export','local-preview','local-import'])
  assert.deepEqual(calls[2].body, { previous_basis_id: old, session_id: session, export_id: exported,
    files: [{ path: 'src/index.html', content: '更新' }], deletions: [], request_id: operation, handoff_digest: 'a'.repeat(64) })
})

test('削除は取得一覧で指定したものだけ。確認取消し・差分変更で中止', async () => {
  let description
  const { model, calls } = fixture({ confirm: text => { description = text; return false } })
  await model.exportLocal()
  await model.previewLocal([], ['other.txt'])
  assert.equal(calls.length, 1)
  await model.previewLocal([], ['old.txt'])
  await model.importLocal()
  assert.match(description, /old\.txt/)
  model.resetLocalPreview()
  await model.importLocal()
  assert.equal(calls.length, 2)
})

test('競合・意図しない削除では取込APIを実行しない', async () => {
  for (const option of [{ conflict: true }, { damaged: true }]) {
    const { model, state, calls } = fixture(option)
    await model.exportLocal()
    await model.previewLocal(selection, [])
    await model.importLocal()
    assert.equal(calls.length, 2)
    assert.ok(state.error)
  }
})

test('保持枠・稼働枠の受理前拒否では記録を解除するが自動再試行しない', async () => {
  for (const code of ['PROVISIONING_RETAINED_CAPACITY_EXCEEDED', 'PROVISIONING_CAPACITY_EXCEEDED']) {
    const { model, calls, values } = fixture({ failure: new ApiError(409, code) })
    await model.exportLocal()
    await model.previewLocal(selection, [])
    await model.importLocal()
    await model.importLocal()
    assert.equal(values.size, 0)
    assert.equal(calls.length, 3)
    assert.equal(model.localReady(), true)
  }
})

test('応答不明時は操作IDだけを保持して同じIDで照会、再送しない', async () => {
  const { model, state, calls, values } = fixture({ failure: new ApiError(0, 'NETWORK_UNKNOWN') })
  await model.exportLocal()
  await model.previewLocal(selection, [])
  await model.importLocal()
  assert.deepEqual(JSON.parse([...values.values()][0]), { request_id: operation, previous_basis_id: old, handoff: true, local: true })
  await model.checkEnvironment()
  await model.exportLocal()
  await model.retryEnvironment()
  await model.importLocal()
  assert.equal(calls.length, 4)
  assert.ok(calls.at(-1).path.endsWith('/requests/' + operation))
  assert.equal(state.environmentRetry, null)
})

test('危険パス、秘密、アーカイブ、UTF8不正、サイズ超過、取得ハッシュ不一致を拒否', async () => {
  for (const path of ['../x.js','C:/x.txt','.git/x.txt','con.txt','private-key.json','app.zip','a/.env.txt']) {
    await assert.rejects(checkedFiles([file(path, 'x')]))
  }
  for (const content of ['token = synthetic', 'PK\x03\x04', new Uint8Array([255]), 'x'.repeat(1024*1024+1)]) {
    await assert.rejects(checkedFiles([file('a.txt', content)]))
  }
  await assert.rejects(checkedFiles([{ ...original('a.txt'), content: '変更' }], true))
})

test('リンク情報、二重拡張子、フォルダー選択、バイナリはプレビュー送信前に拒否', async () => {
  const { model, calls } = fixture()
  await model.exportLocal()
  const relative = file('a.txt', '本文')
  Object.defineProperty(relative.file, 'webkitRelativePath', { value: 'hidden/a.txt' })
  for (const entry of [
    relative, { ...file('a.txt', '本文'), linkTarget: 'outside' },
    ...['a.lnk.txt', 'link.URL.html', 'data.tar.gz.txt', 'data.zip.js', '．git/config.txt',
      'source.env.js', 'env.js', 'user.pfx.txt', 'user.P12.txt', 'app.war.txt', 'internal.git.js',
      'a\u2066.js', 'docs/\u200bfile.html'].map(path => file(path, '内容')),
    ...['inode/symlink', 'application/zip', 'application/octet-stream', 'image/png'].map(type =>
      ({ path: 'a.txt', file: new File(['内容'], 'a.txt', { type }) })),
    ...['%PDF-1.7', 'GIF89a', 'a\u007fb', 'a'.repeat(257) + 'ustar'].map(content => file('a.txt', content)),
  ]) {
    await model.previewLocal([entry], [])
    await model.importLocal()
    assert.equal(calls.length, 1)
  }
  await assert.rejects(checkedFiles([{...original('a.txt'), mode: '120000'}], true))
})

test('別名の親ディレクトリとファイル配下への追加は拒否', async () => {
  await assert.rejects(checkedFiles([file('src/a.txt', 'a'), file('SRC/b.txt', 'b')]))
  await assert.rejects(checkedFiles([file('a.txt', 'a'), file('a.txt/b.txt', 'b')]))
  const { model, calls } = fixture()
  await model.exportLocal()
  await model.previewLocal([file('old.txt/new.txt', 'b')], [])
  assert.equal(calls.length, 1)
})

test('UTF-8のBOM・改行を変えずに本文と相対パスだけを送る', async () => {
  const { model, calls } = fixture()
  const text = '\uFEFF日本語\r\n2行目\n'
  await model.exportLocal()
  await model.previewLocal([file('src/index.html', text)], [])
  assert.deepEqual(calls[1].body.files, [{ path: 'src/index.html', content: text }])
})
