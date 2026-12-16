import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile, mkdir, writeFile } from 'node:fs/promises'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createWorkflow, initialState } from '../src/code-sharing/workflow.mjs'

// 実Firebaseをimportするコンテナーではなく、実際の表示部品を合成propsで描画する。
// listenは呼ばない。HTTP/UDS/外部APIに接続する画面プレビューモードは製品へ追加しない。
const server = await createServer({ configFile: false, plugins: [vue()], logLevel: 'silent',
  server: { middlewareMode: true, hmr: false, watch: null }, appType: 'custom' })
let Panel
try { Panel = (await server.ssrLoadModule('/src/components/CodeSharingPanel.vue')).default }
catch (error) { await server.close(); throw error }
test.after(async () => { await server.close() })
async function render(state, sessionSource = null) {
  const model = createWorkflow({ state, sessionSource, request: async () => { throw Error('通信禁止') } })
  return renderToString(createSSRApp({ render: () => h(Panel, { state, model }) }))
}
function sample() {
  const state = initialState()
  Object.assign(state, { me: { id: 1 }, teamId: 1, projectId: 2, taskId: 3, membership: true,
    teams: [{ id: 1, name: '合成チームA' }], projects: [{ id: 2, name: '合成プロジェクト' }],
    tasks: [{ id: 3, title: '検索表示を改善', status: 'IN_PROGRESS' }],
    basis: { id: '11111111-1111-4111-8111-111111111111', state: 'ACTIVE', started_at: '2026-01-01T00:00:00' },
    environment: { state: 'UNAVAILABLE', launch_enabled: false },
    detail: { id: 1, project_id: 2, title: '検索結果の表示を改善', submitter_name: '合成メンバーB',
      submitted_by: 2, review_decision: 'PENDING', state: 'OPEN', integration: null, created_at: '2026-01-01T00:00:00' },
    reviews: [{ id: 1, title: '検索結果の表示を改善', submitter_name: '合成メンバーB', review_decision: 'PENDING', integration: null }],
    diff: { files: [{ path: 'src/search.txt', change: 'M', patch: '-以前の表示\n+新しい表示', binary: false }] } })
  return state
}
test('実Vue部品が一覧・詳細・差分を描画する', async () => {
  const html = await render(sample())
  for (const word of ['コード共有とレビュー','自分の作業','チームの変更一覧','レビュー待ち','src/search.txt','新しい表示']) assert.ok(html.includes(word))
})
test('HTML・スクリプト・イベント属性をテキストとして描画する', async () => {
  const s = sample(), attack = '<script>alert(1)</script><img src=x onerror=alert(1)>'
  s.detail.title=attack;s.detail.review_reason=attack;s.diff.files[0].path=attack;s.diff.files[0].patch=attack
  const html=await render(s)
  assert.ok(!html.includes('<script>'));assert.ok(!html.includes('<img src=x'));assert.ok(html.includes('&lt;script&gt;'))
  const source=await readFile(new URL('../src/components/CodeSharingPanel.vue',import.meta.url),'utf8')
  assert.ok(!source.includes('v-html'));assert.ok(!source.includes('innerHTML'))
})
test('未接続時に保存済み・取得成功と見せず、収集を無効化する', async () => {
  const html=await render(sample())
  assert.ok(html.includes('保存状態を確認できない'));assert.ok(/disabled[^>]*>保存済み変更を固定して確認/.test(html))
})

test('配備結果不明・休止中には照会を表示し再配備しない', async () => {
  const s = sample()
  for (const state of [{ provisioning_reason: 'PROVISIONING_RESULT_UNKNOWN' },
    { editor_availability: 'SUSPENDED', resume_capacity: false }]) {
    s.environment = { provisioning_enabled: true, provisioning_state: 'FAILED', ...state }
    const html = await render(s)
    assert.ok(html.includes('接続条件を確認'))
    assert.ok(!html.includes('作業環境を再配備'))
    assert.ok(!html.includes('保存した変更を引き継いで続ける'))
  }
})

test('収集の結果不明時は再収集と提出を表示せず同じ要求の照会を残す', async () => {
  const s = sample()
  s.journal = { basis_id: s.basis.id, request_id: '11111111-1111-4111-8111-111111111112', pending: 'COLLECTION' }
  const html = await render(s)
  assert.ok(html.includes('提出結果を確認'))
  assert.ok(!html.includes('保存済み変更を固定して確認'))
  assert.ok(!html.includes('変更を提出</button>'))
})

test('他者の提出は差分の後にレビューでき、自己承認と結果不明時の再操作を表示しない', async () => {
  const s = sample()
  const html = await render(s)
  assert.ok(html.indexOf('承認する') > html.indexOf('src/search.txt'))
  s.reviewUncertain = true
  assert.ok(!(await render(s)).includes('承認する'))
  s.reviewUncertain = false
  s.detail.submitted_by = s.me.id
  assert.ok(!(await render(s)).includes('承認する'))
})

test('方式Cの未保存除外と確認時点の固定内容を説明する', async () => {
  const s=sample()
  s.preview={confirmation_id:'33333333-3333-4333-8333-333333333333',expires_at:'2099-01-01T00:00:00',changes:[],excluded_paths:[],no_change:false}
  const html=await render(s)
  assert.ok(html.includes('未保存の変更は提出されません'))
  assert.ok(html.includes('ここに表示した固定済みの内容だけを提出します'))
})
test('大量の差分を一度に全表示しない', async () => {
  const s=sample();s.diff.files=Array.from({length:1000},(_,i)=>({path:`src/file-${i}`,change:'A',patch:'+'+'x'.repeat(22000)}))
  const html=await render(s)
  assert.equal((html.match(/class="file-diff"/g)||[]).length,40);assert.ok(html.includes('次の40ファイル'));assert.ok(html.length<1000000)
})

test('提出前の確認差分もHTMLを実行せず描画する', async () => {
  const s=sample();s.preview={diff:{files:[{path:'src/main.py',patch:'<script>synthetic</script>',binary:false}],truncated:false}}
  const html=await render(s)
  assert.ok(html.includes('提出前のコード差分'));assert.ok(html.includes('&lt;script&gt;synthetic'))
  assert.ok(!html.includes('<script>synthetic</script>'))
  assert.ok(html.indexOf('変更確認済み') < html.indexOf('提出前のコード差分'))
  assert.ok(html.indexOf('提出前のコード差分') < html.indexOf('変更を提出</button>'))
})
test('提出前の差分表示で省略を明示する', async () => {
  const s=sample();s.preview={diff:{files:Array.from({length:41},(_,i)=>({path:`file-${i}`,patch:i===0?'x'.repeat(20001):'変更'})),truncated:false}}
  const html=await render(s)
  assert.ok(html.includes('表示上限により一部を省略しています。'))
  assert.ok(html.includes('差分の一部を省略しています。'))
  assert.ok(!html.includes('file-40'))
})
test('失効・除外・変更なし・期限切れを表示する', async () => {
  const s=sample();s.basis.state='REVOKED';s.preview={no_change:true,changes:[],excluded_paths:['src/.env'],expires_at:'2000-01-01T00:00:00',excluded_policy_version:1,main_differs:true}
  const html=await render(s)
  for(const word of ['作業基準の失効','変更なし','期限切れ','src/.env','自動統合は行いません'])assert.ok(html.includes(word))
})
test('合成データ専用の静的確認用HTMLを生成する', async () => {
  const html=await render(sample())
  const source=await readFile(new URL('../src/components/CodeSharingPanel.vue',import.meta.url),'utf8')
  const css=source.match(/<style scoped>([\s\S]*?)<\/style>/)[1]
  const directory=new URL('../artifacts/',import.meta.url);await mkdir(directory,{recursive:true})
  await writeFile(new URL('code-sharing-synthetic.html',directory),'<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>合成表示の確認</title><style>'+css+'</style><p>合成データの静的表示です。操作は動作しません。実環境の成功を示すものではありません。</p>'+html+'</html>')
})

test('基準不一致・壊れた操作記録では作業の切替や再配備を案内しない', async () => {
  const s = sample()
  s.environment = { provisioning_enabled:true, provisioning_state:'FAILED' }
  for (const j of [{basis_id:'previous'}, {basis_id:s.basis.id,pending:'INVALID'}]) {
    s.journal = j
    const html = await render(s, async () => null)
    assert.match(html, /現在の作業基準を照合できません/)
    assert.doesNotMatch(html, /作業環境を再配備|保存した変更を引き継いで続ける|次の変更・修正後の提出を準備/)
    assert.match(html, /disabled[^>]*>保存済み変更を固定して確認/)
  }
})
test('完了済み提出の記録を残したまま基準を切り替えない', async () => {
  const s = sample()
  s.journal = {basis_id:s.basis.id,request_id:'recorded',pending:null}
  s.result = {conversion_state:'READY'}
  const html = await render(s, async () => null)
  assert.match(html, /disabled[^>]*>保存した変更を引き継いで続ける/)
  assert.match(html, /disabled[^>]*>最新版を取得/)
  assert.match(html, /環境を切り替える前に「次の変更/)
  assert.match(html, /<button class="secondary"(?![^>]*disabled)[^>]*>次の変更/)
})
test('配備失敗後も同じ準備操作に必要な認証を確認できる', async () => {
  const s = sample()
  s.environment = {provisioning_enabled:true, provisioning_state:'FAILED'}
  s.environmentRetry = {previous_basis_id:s.basis.id}
  const html = await render(s)
  assert.match(html, /<button class="secondary"(?![^>]*disabled)[^>]*>編集セッションを確認/)
  assert.match(html, /disabled[^>]*>同じIDで準備を再実行/)
  assert.match(html, /disabled[^>]*>作業環境を再配備/)
})
