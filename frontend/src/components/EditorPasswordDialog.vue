<template>
  <dialog ref="dialog" aria-labelledby="editor-password-title" @cancel.prevent="cancel">
    <h2 id="editor-password-title">{{ title }}</h2>
    <Login v-if="operation === 'reset' && !reauthenticated" :reauth-user="owner"
      @reauthenticated="reauthenticated = true" />
    <form v-else @submit.prevent="save">
      <p>アカウントのログインパスワードとは別に、担当タスクのEditorで使用するパスワードです。</p>
      <p v-if="operation === 'refill'">次のEditorを準備するため、設定済みの専用パスワードをもう一度入力してください。</p>
      <p v-if="operation === 'reset'">設定済みのEditorは、変更の反映が終わるまで再接続できません。</p>
      <label>Editor専用パスワード（12〜128文字）<input v-model="password" :type="type" required autocomplete="off" /></label>
      <label>確認入力<input v-model="confirmation" :type="type" required autocomplete="off" /></label>
      <label class="visibility"><input v-model="visible" type="checkbox" />パスワードを表示</label>
      <p v-if="error" role="alert">{{ error }}</p>
      <button type="submit" :disabled="saving">{{ saving ? '保存中…' : '設定完了' }}</button>
    </form>
    <button type="button" class="cancel" :disabled="saving" @click="cancel">閉じる</button>
  </dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, shallowRef } from 'vue'
import { onAuthStateChanged } from 'firebase/auth'
import { auth } from '../firebase'
import { apiRequest } from '../services/api'
import { checkEditorPassword, editorPasswordEndpoint, passwordAction } from '../services/editorPassword.mjs'
import Login from './Login.vue'

const dialog = ref(null), owner = shallowRef(null), operation = ref('')
const password = ref(''), confirmation = ref(''), error = ref(''), visible = ref(false)
const reauthenticated = ref(false), saving = ref(false)
const type = computed(() => visible.value ? 'text' : 'password')
const title = computed(() => ({ initialize: 'Editor専用パスワードの初期設定', reset: 'Editor専用パスワードの再設定',
  refill: 'Editor専用パスワードの確認' })[operation.value])
let pending

function finish(ok) {
  const previous = pending
  pending = null
  password.value = confirmation.value = error.value = ''
  reauthenticated.value = visible.value = saving.value = false
  dialog.value?.close()
  owner.value = null
  operation.value = ''
  previous?.resolve(ok)
}

function cancel() { if (!saving.value) finish(false) }
const unsubscribe = onAuthStateChanged(auth, user => {
  if (pending && user?.uid !== pending.user.uid) finish(false)
})
onBeforeUnmount(() => { unsubscribe(); finish(false) })

async function ensure(user, purpose = 'initialize', hooks = {}) {
  if (!user || pending) return false
  const status = await apiRequest(editorPasswordEndpoint, { cache: 'no-store' }, user)
  if (auth.currentUser?.uid !== user.uid || !dialog.value || pending) return false
  const action = passwordAction(status, purpose)
  if (!action) return true
  hooks.beforePrompt?.()
  owner.value = user
  operation.value = action
  dialog.value.showModal()
  return new Promise(resolve => { pending = { resolve, user, version: status.version, hooks } })
}
defineExpose({ ensure })

async function save() {
  if (!pending || saving.value) return
  error.value = checkEditorPassword(password.value, confirmation.value)
  if (error.value) return
  const request = pending
  if (auth.currentUser?.uid !== request.user.uid) { finish(false); return }
  if (operation.value === 'reset' && !reauthenticated.value) return
  saving.value = true
  try {
    if (request.hooks.beforeSave?.() === false) {
      error.value = 'エディターを開くには、このサイトのポップアップを許可してください。'
      return
    }
    await apiRequest(editorPasswordEndpoint, { method: 'PUT', cache: 'no-store', body: JSON.stringify({
      password: password.value, version: request.version, operation: operation.value
    }) }, request.user)
    if (pending === request) finish(true)
  } catch (err) {
    if (pending !== request) return
    request.hooks.saveFailed?.()
    password.value = confirmation.value = ''
    if (operation.value === 'reset' && err?.status === 403) reauthenticated.value = false
    if (err?.status === 409) error.value = '設定が変更された可能性があります。閉じて状態を確認してください。'
    else if (operation.value === 'refill' && err?.status === 403) error.value = '設定済みの専用パスワードを確認してください。忘れた場合はHomeで再設定できます。'
    else error.value = '保存を確認できません。入力または設定状況を確認してください。'
  } finally {
    if (pending === request) saving.value = false
  }
}
</script>

<style scoped>
dialog { width: min(26rem, 86vw); box-sizing: border-box; padding: 1.6rem; border: 1px solid #cbd5e1;
  border-radius: 12px; color: #1e293b; font: inherit; }
dialog::backdrop { background: rgb(15 23 42 / 45%); }
h2 { font-size: 1.3rem; margin: 0 0 1rem; }
p { line-height: 1.5; }
label { display: grid; gap: .35rem; margin: .85rem 0; }
input:not([type="checkbox"]) { font: inherit; padding: .6rem; border: 1px solid #94a3b8; border-radius: 5px; }
.visibility { display: flex; align-items: center; }
button { padding: .6rem 1rem; border: 0; border-radius: 5px; background: #2456a4; color: white; cursor: pointer; }
.cancel { margin-top: .6rem; background: #e2e8f0; color: #1e293b; }
[role="alert"] { color: #9f2525; }
</style>
