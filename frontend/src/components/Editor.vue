<template>
  <div class="editor-page">
    <header class="editor-header">
      <h2>Code Editor</h2>
      <div class="header-actions">
        <span class="current-file">{{ activeFile?.name ?? 'ファイル未選択' }}</span>
        <button @click="saveFile" :disabled="busy || !activeFile || !isDirty(activeFile)">
          {{ busy ? '処理中...' : '保存' }}
        </button>
        <button @click="deleteFile" :disabled="busy || !activeFile || files.length <= 1">
          ファイル削除
        </button>
      </div>
    </header>

    <div class="editor-main">
      <aside class="file-sidebar">
        <h3>ファイル一覧</h3>
        <div class="file-create">
          <input
            v-model="newFileName"
            placeholder="例：sample.py"
            :disabled="busy"
            @keyup.enter="addFile"
          />
          <button @click="addFile" :disabled="busy">+</button>
        </div>
        <ul class="file-list">
          <li
            v-for="file in files"
            :key="file.id"
            :class="{ active: file.id === activeFileId, unsaved: isDirty(file) }"
            @click="activeFileId = file.id"
          >
            {{ file.name }}
          </li>
        </ul>
        <p v-if="!files.length && !busy" class="status-message">ファイルがありません。新規作成してください。</p>
      </aside>

      <section class="editor-workspace">
        <div class="editor-toolbar">
          <span>{{ activeFile?.name ?? 'ファイルなし' }}</span>
          <select v-if="activeFile" v-model="activeFile.language" :disabled="busy">
            <option value="python">Python</option>
            <option value="javascript">JavaScript</option>
            <option value="html">HTML</option>
            <option value="css">CSS</option>
            <option value="typescript">TypeScript</option>
            <option value="json">JSON</option>
            <option value="plaintext">Plain Text</option>
          </select>
        </div>
        <p v-if="message" class="status-message" :class="{ error: hasError }" role="status">{{ message }}</p>
        <div v-if="activeFile" class="editor-container">
          <VueMonacoEditor
            :key="activeFile.id"
            v-model:value="editorCode"
            :language="activeFile.language"
            theme="vs-dark"
            :options="editorOptions"
          />
        </div>
        <p v-else class="empty-state">{{ busy ? '読み込み中...' : '左側からファイルを作成してください。' }}</p>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { useRoute } from 'vue-router'
import { VueMonacoEditor } from '@guolao/vue-monaco-editor'
import { auth } from '../firebase'

const route = useRoute()

// ブラウザからアクセスするFastAPIのURL（Docker内部のbackendではない）
const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'
const files = ref([])
const activeFileId = ref(null)
const newFileName = ref('')
const busy = ref(false)
const message = ref('')
const hasError = ref(false)

const activeFile = computed(() => files.value.find(f => f.id === activeFileId.value) ?? null)
const editorCode = computed({
  get: () => activeFile.value?.content ?? '',
  set: value => { if (activeFile.value) activeFile.value.content = value }
})

// サーバーから最後に保存した内容と比較する
const saved = new Map()
const snapshot = f => JSON.stringify([f.name, f.language, f.content])
const isDirty = f => f && snapshot(f) !== saved.get(f.id)
const anyDirty = () => files.value.some(isDirty)

function showMessage(text, error = false) {
  message.value = text
  hasError.value = error
}

async function apiRequest(path, options = {}) {
  const user = auth.currentUser
  if (!user) throw new Error('ログイン状態を確認できません。再ログインしてください。')
  const token = await user.getIdToken()
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...options.headers
    }
  })
  if (!response.ok) {
    let detail = ''
    try {
      const data = await response.json()
      detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail ?? '')
    } catch { /* JSONでないエラーも扱う */ }
    throw new Error(`APIエラー (${response.status})${detail ? ': ' + detail : ''}`)
  }
  return response.json()
}

const getLanguage = fileName => ({
  py: 'python', js: 'javascript', html: 'html', css: 'css',
  ts: 'typescript', json: 'json'
}[fileName.split('.').pop().toLowerCase()] || 'plaintext')

async function loadFiles() {
  busy.value = true
  showMessage('ファイルを読み込み中...')
  try {
    const data = await apiRequest('/api/files')
    files.value = data
    saved.clear()
    data.forEach(f => saved.set(f.id, snapshot(f)))
    const requestedFileId = String(route.query.fileId || '')
    activeFileId.value =
      data.find(file => String(file.id) === requestedFileId)?.id ??
      data[0]?.id ??
      null
    showMessage('ファイルを読み込みました')
  } catch (error) {
    showMessage(error.message, true)
  } finally {
    busy.value = false
  }
}

async function addFile() {
  if (busy.value) return
  let name = newFileName.value.trim()
  if (!name) return showMessage('ファイル名を入力してください', true)
  if (!name.includes('.')) name += '.py'
  if (files.value.some(f => f.name === name)) return showMessage('同じ名前のファイルが存在します', true)

  busy.value = true
  try {
    const file = await apiRequest('/api/files', {
      method: 'POST',
      body: JSON.stringify({ name, language: getLanguage(name), content: '' })
    })
    files.value.push(file)
    saved.set(file.id, snapshot(file))
    activeFileId.value = file.id
    newFileName.value = ''
    showMessage(`${name} を作成しました`)
  } catch (error) {
    showMessage(error.message, true)
  } finally {
    busy.value = false
  }
}

async function saveFile() {
  if (busy.value || !activeFile.value) return
  const file = activeFile.value
  // 通信中に別ファイルへ移動しても対象を取り違えない
  const payload = { name: file.name, language: file.language, content: file.content }
  busy.value = true
  try {
    await apiRequest(`/api/files/${file.id}`, {
      method: 'PUT',
      body: JSON.stringify(payload)
    })
    saved.set(file.id, JSON.stringify([payload.name, payload.language, payload.content]))
    recordRecentFile(file)
    showMessage(`${file.name} を保存しました`)
  } catch (error) {
    showMessage(error.message, true)
  } finally {
    busy.value = false
  }
}

async function deleteFile() {
  if (busy.value || !activeFile.value || files.value.length <= 1) return
  const file = activeFile.value
  if (!confirm(`${file.name} をデータベースから削除しますか？`)) return
  busy.value = true
  try {
    await apiRequest(`/api/files/${file.id}`, { method: 'DELETE' })
    files.value = files.value.filter(f => f.id !== file.id)
    saved.delete(file.id)
    activeFileId.value = files.value[0]?.id ?? null
    showMessage(`${file.name} を削除しました`)
  } catch (error) {
    showMessage(error.message, true)
  } finally {
    busy.value = false
  }
}

function recordRecentFile(file) {
  const userKey = auth.currentUser?.uid
  if (!userKey) return

  const storageKey = `recent-file-history:${userKey}`
  let history = []
  try {
    history = JSON.parse(window.localStorage.getItem(storageKey) || "[]")
  } catch {
    history = []
  }

  const entry = {
    id: String(file.id),
    name: file.name,
    path: "個人ファイル",
    updatedAt: new Date().toISOString(),
    userId: userKey,
    teamId: route.query.teamId ? String(route.query.teamId) : null,
    projectId: route.query.projectId ? String(route.query.projectId) : null
  }

  history = [
    entry,
    ...history.filter(item => item.id !== entry.id)
  ].slice(0, 10)

  window.localStorage.setItem(storageKey, JSON.stringify(history))
}

function warnBeforeUnload(event) {
  if (!anyDirty()) return
  event.preventDefault()
  event.returnValue = ''
}

onMounted(() => {
  window.addEventListener('beforeunload', warnBeforeUnload)
  loadFiles()
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', warnBeforeUnload))

const editorOptions = {
  automaticLayout: true,
  fontSize: 14,
  minimap: { enabled: true },
  scrollBeyondLastLine: false,
  wordWrap: 'on'
}
</script>

<style scoped>
.editor-page {
  height: 100vh;
  width: 100%;
  display: flex;
  flex-direction: column;
  background: #1e1e1e;
  color: white;
}

.editor-header {
  min-height: 55px;
  padding: 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #252526;
}

.editor-header h2 {
  font-size: 18px;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 15px;
}

button {
  padding: 7px 12px;
  color: white;
  background: #3c3c3c;
  border: 1px solid #555;
  border-radius: 4px;
  cursor: pointer;
}

button:hover {
  background: #505050;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.editor-main {
  flex: 1;
  min-height: 0;
  display: flex;
}

.file-sidebar {
  width: 230px;
  flex-shrink: 0;
  padding: 15px;
  background: #252526;
  border-right: 1px solid #444;
}

.file-sidebar h3 {
  font-size: 15px;
  margin-bottom: 15px;
}

.file-create {
  display: flex;
  gap: 5px;
  margin-bottom: 15px;
}

.file-create input {
  width: 100%;
  min-width: 0;
  padding: 7px;
  color: white;
  background: #333;
  border: 1px solid #555;
}

.file-list {
  list-style: none;
  padding: 0;
  margin: 0;
}

.file-list li {
  padding: 9px;
  cursor: pointer;
  border-radius: 4px;
  font-size: 14px;
}

.file-list li:hover {
  background: #383838;
}

.file-list li.active {
  background: #094771;
}

.editor-workspace {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.editor-toolbar {
  height: 40px;
  padding: 0 15px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #2d2d2d;
}

.editor-toolbar select {
  padding: 5px 10px;
  color: white;
  background: #333;
  border: 1px solid #555;
}

.editor-container {
  flex: 1;
  min-height: 0;
}

.file-list li.unsaved::after {
  content: ' ●';
  color: #e4b65a;
}

.status-message {
  font-size: 12px;
  color: #b9c8d8;
}

.status-message.error {
  color: #ff9b9b;
}

.empty-state {
  padding: 20px;
  color: #aaa;
}
</style>


