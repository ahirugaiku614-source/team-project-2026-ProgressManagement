import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import fs from 'node:fs'
import { passwordAction, checkEditorPassword } from '../src/services/editorPassword.mjs'

const unset = { configured: false, version: 0, available: 0 }
const set = { configured: true, version: 1, available: 2 }
test('初期設定は利用者単位で一度、補充は新規配備時だけ', () => {
  assert.equal(passwordAction(unset, 'initialize'), 'initialize')
  assert.equal(passwordAction(set, 'initialize'), null)
  assert.equal(passwordAction(set, 'provision'), null)
  assert.equal(passwordAction({ ...set, available: 0 }, 'initialize'), null)
  assert.equal(passwordAction({ ...set, available: 0 }, 'provision'), 'refill')
  assert.equal(passwordAction(set, 'manage'), 'reset')
  assert.throws(() => passwordAction({}, 'initialize'))
})
test('確認入力・長さ・制御文字・両端空白の検証', () => {
  const valid = 'fixture専用パスワード'
  assert.equal(checkEditorPassword(valid, valid), '')
  for (const invalid of ['short', valid + ' ', valid + '\u0001', 'a'.repeat(129)]) {
    assert.notEqual(checkEditorPassword(invalid, invalid), '')
  }
  assert.notEqual(checkEditorPassword(valid, valid + 'X'), '')
})

const component = name => fs.readFileSync(new URL('../src/components/' + name + '.vue', import.meta.url), 'utf8')
const fn = (source, name, next) => source.slice(source.indexOf('async function ' + name + '('),
                                                source.indexOf('async function ' + next + '('))
test('チーム新規作成の成功を保存してから初期設定し、元のプロジェクト作成を1回だけ続行', async () => {
  const user = { uid: 'fixture' }, events = [], team = { id: 7 }
  const scope = vm.createContext({
    pendingOperation:{ value: { mode: 'create', teamId: null, teamKey: 'team', projectKey:'project' } },
    joinedTeam: {}, validateEntity: x => x, assertSession() {},
    apiRequest: async url => { events.push(url); return url === '/api/teams' ? team : { id:8 } },
    getUserTeams: () => [team], saveOperation: op => events.push('saved-' + op.teamId),
    passwordSetup: { value:{ ensure: async actual => { assert.equal(actual, user); events.push('setup'); return true } } },
    finishRegistration: () => events.push('home'),
  })
  vm.runInContext(fn(component('ProjectRegister'), 'createProject', 'useExistingProject'), scope)
  await scope.createProject({ user })
  assert.deepEqual(events, ['/api/teams','saved-7','setup','/api/teams/7/projects','home'])
})
test('招待で参加した直後に初期設定を開き、チーム参加を再送しない', async () => {
  const events = [], team = { id: 3 }, user = { uid:'fixture' }
  const scope = vm.createContext({
    selectedTeamId:{ value:null }, inviteCode:{ value:'synthetic' }, joinedTeam:{}, validateEntity: x => x,
    apiRequest: async url => { events.push(url); return team }, assertSession() {}, clearProjectStatusCache() {},
    loadProjects: () => events.push('projects'),passwordSetup:{value:{ensure: u => {assert.equal(u,user);events.push('setup')}}},
  })
  vm.runInContext(fn(component('ProjectRegister'),'joinExistingTeam','finishRegistration'),scope)
  await scope.joinExistingTeam({user})
  assert.deepEqual(events,['/api/teams/join','projects','setup'])
  assert.equal(scope.joinedTeam.value.id,3)
})
test('初回Editor利用は設定完了後に元の担当タスクで再開し、予備タブを片付ける', async () => {
  const source = component('Home')
  const target = { id:3,teamId:2,project_id:1 }, user = {uid:'fixture'}, tabs = []
  const scope=vm.createContext({
    editorBusy:{value:false},taskLoading:{value:false},editorTarget:{value:target},editorNotice:{value:''},
    auth:{currentUser:user},editorUser:null,editorWindow:null,editorModel:null,
    window:{open:()=>{const tab={document:{body:{}},closed:false,close(){this.closed=true},location:{replace(url){tab.url=url}}};tabs.push(tab);return tab}},
    passwordSetup:{value:{ensure: async (u, reason, hooks) => {
      assert.equal(u,user);assert.equal(reason,'initialize');hooks.beforePrompt();hooks.beforeSave();return true
    }}},
    createBrowserWorkflow:()=>({state:{},dispose(){}}),
    prepareHomeEditor:async (_model,t,current)=>{assert.equal(t,target);assert.ok(current());return '/code-server/fixture/'}
  })
  vm.runInContext(source.slice(source.indexOf('async function goToEditor()'), source.indexOf('// ログアウト機能')),scope)
  await scope.goToEditor()
  assert.equal(tabs.length,2)
  assert.equal(tabs[0].closed,true)
  assert.equal(tabs[1].url,'/code-server/fixture/')
})

test('再設定ではFirebase再認証の成功とトークン更新を待ち、通常ログイン処理を実行しない', async () => {
  const source = component('Login')
  const run = source.slice(source.indexOf('const handleSubmit ='), source.indexOf('const getJapaneseErrorMessage'))
  const events = []
  const user = { uid: 'fixture', email: 'fixture@example.invalid', async getIdToken(force) {
    assert.equal(force, true); events.push('token')
  } }
  let allow = false
  const scope = vm.createContext({
    props: { reauthUser: user }, auth: { currentUser: user }, errorMessage: { value:'' },
    isLoading: {value: false}, password: {value:'firebase-fixture-only'}, getJapaneseErrorMessage: () => 'error',
    EmailAuthProvider: { credential: () => ({}) },
    reauthenticateWithCredential: async actual => {
      assert.equal(actual,user); events.push('reauth')
      if (!allow) throw new Error('fixture')
    },
    emit: event => events.push(event),
  })
  vm.runInContext(run + '\nthis.submit = handleSubmit', scope)
  await scope.submit()
  assert.deepEqual(events, ['reauth'])
  assert.equal(scope.password.value, '')
  allow = true
  await scope.submit()
  assert.deepEqual(events, ['reauth','reauth','token','reauthenticated'])
})
