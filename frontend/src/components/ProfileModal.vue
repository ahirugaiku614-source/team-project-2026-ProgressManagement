<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { readAvatar, changeAvatar } from '../services/avatars'
import { auth } from '../firebase'
import { getCurrentUser, saveName } from '../services/taskApi'

const emit = defineEmits(['close', 'saved'])
const dialog = ref(null)
const user = ref(null)
const editing = ref(false)
const draft = ref('')
const saving = ref(false)
const error = ref('')
const panel = ref(null)
const picker = ref(null)
const file = ref(null)
const saved = ref('')
const preview = ref('')
const broken = ref(false)
const loading = ref(true)
let disposed = false
let down = null
let released = false

function outside(event) {
  const box = panel.value.getBoundingClientRect()
  const x = Math.min(40, box.left / 2)
  const y = Math.min(40, Math.max(0, box.top / 2))
  return event.target === dialog.value && (event.clientX < box.left - x ||
    event.clientX > box.right + x || event.clientY < box.top - y || event.clientY > box.bottom + y)
}

function press(event) {
  released = false
  down = event.button === 0 && outside(event) ? event.pointerId : null
}

function release(event) {
  released = down === event.pointerId && outside(event)
  down = null
}

function background(event) {
  if (released && outside(event)) close()
  released = false
}

function setSaved(image) {
  if (disposed) return
  URL.revokeObjectURL(saved.value)
  saved.value = image ? URL.createObjectURL(image.blob) : ''
  broken.value = false
}

onBeforeUnmount(() => {
  disposed = true
  URL.revokeObjectURL(saved.value)
  URL.revokeObjectURL(preview.value)
})

async function selectImage(event) {
  const choice = event.target.files[0]
  event.target.value = ''
  if (!choice) return
  const types = { jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp' }
  const ext = choice.name.toLowerCase().split('.').pop()
  if (types[ext] !== choice.type) {
    error.value = '対応していない画像形式です。'
    return
  }
  if (choice.size > 5 * 1024 * 1024) {
    error.value = '画像サイズは5MB以下にしてください。'
    return
  }
  loading.value = true
  const image = new Image()
  image.src = URL.createObjectURL(choice)
  try {
    await image.decode()
    if (disposed) return
    if (image.naturalWidth * image.naturalHeight > 16000000 ||
        Math.max(image.naturalWidth, image.naturalHeight) > 8192) {
      error.value = '画像は1600万画素以下、各辺8192px以下にしてください。'
      return
    }
    URL.revokeObjectURL(preview.value)
    preview.value = image.src
    file.value = choice
    error.value = ''
  } catch {
    error.value = '画像を読み込めませんでした。'
  } finally {
    if (preview.value !== image.src) URL.revokeObjectURL(image.src)
    loading.value = false
  }
}

async function resetImage() {
  if (saving.value || !window.confirm('初期アイコンに戻しますか？')) return
  await save(true)
}

onMounted(async () => {
  dialog.value.showModal()
  try {
    const profile = await getCurrentUser()
    if (!profile || profile.firebase_uid !== auth.currentUser?.uid) {
      throw new Error('再ログインしてください。')
    }
    user.value = profile
    setSaved(await readAvatar(profile.id).catch(() => {
      error.value = 'アイコンを取得できませんでした。'
      return null
    }))
  } catch (err) {
    error.value = 'プロフィールを取得できません。' + err.message
  } finally {
    loading.value = false
  }
})

function close() {
  if (saving.value) return
  if ((editing.value || file.value) &&
      !window.confirm('保存されていない変更があります。変更を破棄して閉じますか？')) return
  dialog.value.close()
  emit('close')
}

function cancel() {
  URL.revokeObjectURL(preview.value)
  preview.value = ''
  file.value = null
  editing.value = false
  draft.value = user.value.name || ''
  error.value = ''
}

async function save(reset = false) {
  if (saving.value || loading.value || (!reset && !editing.value && !file.value)) return
  saving.value = true
  try {
    if (editing.value) {
      user.value = await saveName(draft.value, user.value.firebase_uid)
      emit('saved', user.value)
    } else {
      setSaved(await changeAvatar(user.value, file.value))
    }
    cancel()
  } catch (err) {
    error.value = '保存できませんでした。' + err.message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" aria-labelledby="profile-title" @cancel.self.prevent="close"
      @pointerdown="press" @pointerup="release" @pointercancel="down = null; released = false"
      @click.self.stop="background" @keydown.esc.stop>
      <section ref="panel">
        <button class="close" aria-label="閉じる" :disabled="saving" @click="close">×</button>
        <h2 id="profile-title">プロフィール</h2>
        <img v-if="preview || (saved && !broken)" :src="preview || saved"
          :alt="preview ? '保存前のプレビュー' : 'プロフィール画像'" @error="broken = true" />
        <svg v-else viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <circle cx="12" cy="8" r="4"/>
          <path d="M4 22a8 8 0 0 1 16 0Z"/>
        </svg>
        <div v-if="user && !editing" class="icons">
          <input ref="picker" hidden type="file" accept=".jpg,.jpeg,.png,.webp" @change="selectImage" />
          <button :disabled="loading || saving" @click="picker.click()">アイコン変更</button>
          <button v-if="saved && !file" :disabled="loading || saving" @click="resetImage">初期アイコンに戻す</button>
          <small>{{ file ? 'プレビュー（未保存）' : 'JPEG・PNG・WebP（5MB以下）' }}</small>
        </div>
        <form v-if="user" @submit.prevent="(editing || file) && save()">
          <dl>
            <dt>ユーザー名</dt>
            <dd v-if="editing">
              <input v-model="draft" aria-label="ユーザー名" placeholder="1〜50文字" :disabled="saving" required />
            </dd>
            <dd v-else>{{ user.name?.trim() || '名前未設定' }}</dd>
            <dt>ユーザーID</dt><dd>{{ user.id }}</dd>
            <dt>メールアドレス</dt><dd>{{ auth.currentUser?.email || user.email }}</dd>
          </dl>
          <footer v-if="editing || file">
            <button type="button" :disabled="saving || loading" @click="cancel">キャンセル</button>
            <button class="primary" :disabled="saving || loading">{{ saving ? '保存中…' : '保存' }}</button>
          </footer>
          <footer v-else>
            <button type="button" class="primary" :disabled="saving || loading" @click="draft = user.name || ''; editing = true; error = ''">編集</button>
          </footer>
        </form>
        <p v-else-if="!error">読み込み中…</p>
        <p v-if="error" role="alert">{{ error }}</p>
      </section>
      <aside>プロフィール画面から離れた背景をクリックすると閉じます。</aside>
    </dialog>
  </Teleport>
</template>

<style scoped>
dialog {
  width: 100%;
  height: 100%;
  max-width: none;
  max-height: none;
  margin: 0;
  padding: 0;
  border: none;
  background: transparent;
  overscroll-behavior: contain;
}
dialog[open] { display: flex; box-sizing: border-box; padding: 12px 0 64px; }
aside {
  position: fixed;
  bottom: 10px;
  right: 10px;
  max-width: calc(100vw - 40px);
  padding: 5px 9px;
  background: #1e293be6;
  color: white;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.5;
  pointer-events: none;
}
@media (min-width: 960px) {
  aside { bottom: 110px; max-width: min(350px, calc(50vw - 255px)); }
}
.icons { display: flex; justify-content: center; flex-wrap: wrap; gap: 6px; font-size: 13px; }
.icons small { width: 100%; text-align: center; color: #52647b; }
dialog::backdrop { background: rgb(15 23 42 / 32%); }
section {
  position: relative;
  max-height: calc(100dvh - 76px);
  overflow-y: auto;
  box-sizing: border-box;
  margin: auto;
  width: min(420px, 94vw);
  padding: 28px;
  border-radius: 16px;
  background: white;
  color: #1e293b;
  box-shadow: 0 16px 50px #0f172a24;
  overflow-wrap: anywhere;
}
h2 { margin: 0; font-size: 19px; }
svg, img { display: block; margin: 16px auto 10px; width: 72px; height: 72px; object-fit: cover; border-radius: 50%; background: #e3efff; color: #307ae0; }
dt { margin-top: 16px; color: #52647b; font-size: 13px; }
dd { margin: 4px 0 0; font-weight: 600; }
input, button { font: inherit; padding: 9px 14px; border: 1px solid #cbd5e1; border-radius: 7px; background: white; color: inherit; }
input { width: 100%; box-sizing: border-box; }
footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 26px; }
button { cursor: pointer; }
.close { position: absolute; top: 13px; right: 13px; border: none; font-size: 23px; }
.primary { background: #1766ce; border-color: transparent; color: white; min-width: 80px; }
button:disabled { opacity: .55; cursor: wait; }
[role=alert] { color: #b42318; }
</style>
