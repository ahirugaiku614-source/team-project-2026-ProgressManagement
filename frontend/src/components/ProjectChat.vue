<template>
  <aside class="chat-panel">
    <section class="chat-shell">
      <header class="chat-header">
        <label>チャット
          <select v-model="mode">
            <option value="project">プロジェクトチャット</option>
            <option value="direct">個人チャット</option>
          </select>
        </label>
        <label v-if="mode === 'project'">プロジェクト
          <select :value="projectId || ''" @change="$emit('project-change', Number($event.target.value))" :disabled="!projects.length">
            <option v-if="!projects.length" value="">プロジェクトがありません</option>
            <option v-for="project in projects" :key="project.id" :value="project.id">{{ project.name }}</option>
          </select>
        </label>
        <label v-else>相手
          <select :value="partnerId || ''" @change="openConversation(Number($event.target.value))">
            <option value="">メンバーを選択</option>
            <option v-for="member in peers" :key="member.user_id" :value="member.user_id">{{ member.name || member.email }}</option>
          </select>
        </label>
      </header>
      <div ref="messageList" class="messages" aria-live="polite">
        <button v-if="hasOlder" class="older-button" type="button" :disabled="loadingOlder" @click="loadOlder">過去のメッセージを読み込む</button>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <p v-else-if="!channel" class="empty">{{ mode === 'project' ? 'プロジェクトを選択してください。' : '相手を選択してください。' }}</p>
        <p v-else-if="loading" class="status">読み込み中…</p>
        <p v-else-if="!messages.length" class="empty">メッセージはまだありません。</p>
        <article v-for="item in messages" :key="item.id" class="message-row" :class="{ mine: (item.user_id ?? item.sender_id) === currentUserId }">
          <div class="message-bubble">
            <strong>{{ item.sender_name || 'メンバー' }}</strong>
            <p>{{ item.message }}</p>
            <time :datetime="isoTime(item.created_at)">{{ formatTime(item.created_at) }}</time>
          </div>
        </article>
      </div>
      <form class="composer" @submit.prevent="sendMessage">
        <textarea v-model="draft" rows="2" maxlength="2000" :disabled="!channel || denied || sending || loading" placeholder="メッセージを入力…" @keydown="onKeydown"></textarea>
        <button type="submit" :disabled="!channel || denied || sending || loading || !draft.trim()">{{ sending ? '送信中…' : '送信' }}</button>
      </form>
    </section>
  </aside>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { apiRequest } from '../services/api'
import { messageTimeline } from '../services/messageTimeline.mjs'

const props = defineProps({
  teamId: Number, projectId: Number, currentUserId: Number,
  projects: { type: Array, default: () => [] },
  members: { type: Array, default: () => [] }
})
defineEmits(['project-change'])
const mode = ref('project')
const partnerId = ref(null)
const conversationId = ref(null)
const peers = computed(() => props.members.filter(m => m.user_id !== props.currentUserId))
const channel = computed(() => {
  if (!props.teamId) return null
  const type = mode.value === 'project' ? 'projects' : 'conversations'
  const id = mode.value === 'project' ? props.projectId : conversationId.value
  return id ? `/api/teams/${props.teamId}/${type}/${id}/messages` : null
})
const messages = ref([]), draft = ref(''), error = ref('')
const loading = ref(false), loadingOlder = ref(false), sending = ref(false)
const denied = ref(false), hasOlder = ref(false), messageList = ref(null)
let timeline, timer, version = 0, selection = 0

watch(() => [props.teamId, mode.value], () => {
  selection++
  partnerId.value = null
  conversationId.value = null
  error.value = ''
}, { flush: 'sync' })

async function openConversation(id) {
  const current = ++selection
  conversationId.value = null
  partnerId.value = id || null
  if (!id) return
  try {
    const data = await apiRequest(`/api/teams/${props.teamId}/conversations`, {
      method: 'POST', body: JSON.stringify({ target_user_id: id })
    })
    if (current === selection) conversationId.value = data.id
  } catch {
    if (current === selection) {
      partnerId.value = null
      error.value = '個人チャットを開けませんでした。'
    }
  }
}

function reportError(err, fallback) {
  if ([401,403,404].includes(err.status)) {
    denied.value = true
    messages.value = []
    draft.value = ''
    hasOlder.value = false
    error.value = 'このチャットを利用できません。'
    version++
    clearTimeout(timer)
    loading.value = sending.value = loadingOlder.value = false
  } else {
    error.value = fallback
  }
}

watch(channel, (url) => {
  const current = ++version
  clearTimeout(timer)
  timeline = messageTimeline()
  messages.value = []
  draft.value = error.value = ''
  denied.value = hasOlder.value = sending.value = loadingOlder.value = false
  loading.value = Boolean(url)
  if (!url) return

  async function poll() {
    try {
      const query = timeline.query()
      const rows = await apiRequest(url + query)
      if (current !== version) return
      if (query === '?limit=50') hasOlder.value = rows.length === 50
      messages.value = timeline.merge(rows, true)
      if (rows.length) await scrollToLatest(current)
    } catch (err) {
      if (current === version) reportError(err, 'メッセージを取得できませんでした。')
    } finally {
      if (current === version) {
        loading.value = false
        timer = setTimeout(poll, 3000)
      }
    }
  }
  poll()
}, { immediate: true, flush: 'sync' })

async function scrollToLatest(current) {
  await nextTick()
  if (current === version && messageList.value) messageList.value.scrollTop = messageList.value.scrollHeight
}

async function loadOlder() {
  if (loadingOlder.value || !hasOlder.value) return
  const current = version
  const height = messageList.value.scrollHeight
  loadingOlder.value = true
  try {
    const rows = await apiRequest(channel.value + `?before_id=${messages.value[0].id}&limit=50`)
    if (current !== version) return
    messages.value = timeline.merge(rows)
    hasOlder.value = rows.length === 50
    await nextTick()
    if (current === version && messageList.value) messageList.value.scrollTop += messageList.value.scrollHeight - height
  } catch (err) {
    if (current === version) reportError(err, '過去のメッセージを取得できませんでした。')
  } finally {
    if (current === version) loadingOlder.value = false
  }
}

async function sendMessage() {
  const message = draft.value.trim()
  if (!message || !channel.value || denied.value || sending.value || loading.value) return
  const current = version
  sending.value = true
  try {
    const sent = await apiRequest(channel.value, { method: 'POST', body: JSON.stringify({ message }) })
    if (current !== version) return
    messages.value = timeline.merge([sent])
    draft.value = error.value = ''
    await scrollToLatest(current)
  } catch (err) {
    if (current === version) reportError(err, '送信結果を確認できません。表示を確認してください。')
  } finally {
    if (current === version) sending.value = false
  }
}

function onKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    sendMessage()
  }
}

const formatter = new Intl.DateTimeFormat('ja-JP', {timeZone:'Asia/Tokyo',hour:'2-digit',minute:'2-digit'})
function isoTime(value) {
  return typeof value === 'string' && !/(Z|[+-]\d{2}:\d{2})$/.test(value) ? value + 'Z' : value
}
function formatTime(value) { return formatter.format(new Date(isoTime(value))) }
onBeforeUnmount(() => { version++; selection++; clearTimeout(timer) })
</script>
<style scoped>
* { box-sizing: border-box; }
.chat-panel { flex: 0 1 360px; width: 360px; min-width: 270px; height: 100%; min-height: 0; padding: 16px; background: #e2e8f0; overflow: hidden; }
.chat-shell { height: 100%; max-width: 400px; margin: auto; min-height: 0; padding: 18px; border-radius: 12px; background: #17677d; display: flex; flex-direction: column; gap: 12px; }
.chat-header { flex-shrink: 0; display: flex; flex-direction: column; gap: 10px; color: white; }
.chat-header > div { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.chat-header small { color: #dbeafe; font-size: 12px; }
.chat-header label { min-width: 0; padding: 8px 10px; border-radius: 7px; background: white; color: #64748b; display: flex; flex-direction: column; gap: 3px; font-size: 10px; }
.chat-header select { width: 100%; min-width: 0; border: 0; background: white; color: #172033; font-size: 15px; font-weight: 700; }
.messages { flex: 1; min-height: 0; overflow-y: auto; padding: 12px 8px; border-radius: 9px; background: #f8fafc; display: flex; flex-direction: column; gap: 10px; }
.message-row { display: flex; justify-content: flex-start; }
.message-row.mine { justify-content: flex-end; }
.message-bubble { max-width: 85%; padding: 8px 11px; border-radius: 12px 12px 12px 3px; background: white; color: #172033; box-shadow: 0 1px 3px #0f172a18; overflow-wrap: anywhere; }
.mine .message-bubble { border-radius: 12px 12px 3px 12px; background: #dbeafe; }
.message-bubble strong { display: block; margin-bottom: 3px; color: #334155; font-size: 11px; }
.message-bubble p { margin: 0; white-space: pre-wrap; font-size: 14px; line-height: 1.5; }
.message-bubble time { display: block; margin-top: 4px; color: #64748b; text-align: right; font-size: 10px; }
.empty, .status { margin: auto; color: #64748b; text-align: center; font-size: 13px; }
.older-button { flex-shrink: 0; align-self: center; border: 0; border-radius: 5px; padding: 6px 9px; background: #e2e8f0; color: #334155; font-size: 11px; }
.error { flex-shrink: 0; margin: 0; padding: 7px 9px; border-radius: 6px; background: #fee2e2; color: #991b1b; font-size: 12px; overflow-wrap: anywhere; }
.composer { flex-shrink: 0; display: flex; align-items: stretch; gap: 8px; }
.composer textarea { flex: 1; min-width: 0; resize: vertical; min-height: 44px; max-height: 130px; padding: 9px; border: 0; border-radius: 7px; font: inherit; font-size: 14px; }
.composer button { flex-shrink: 0; padding: 0 13px; border: 0; border-radius: 7px; background: #bfdbfe; color: #172033; font-weight: 700; }
.composer button:disabled { opacity: .55; cursor: not-allowed; }
@media (max-width: 1100px) { .chat-panel { flex-basis: 300px; width: 300px; padding: 10px; } .chat-shell { padding: 12px; } }
@media (max-width: 760px) { .chat-panel { flex: 0 0 100%; width: 100%; height: min(70vh, 620px); padding: 8px; } .chat-shell { max-width: none; } }
</style>
