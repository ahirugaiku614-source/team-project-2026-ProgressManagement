<template>
  <aside class="communication-panel" :class="{ collapsed }">
    <header class="communication-header">
      <span class="chat-icon" aria-hidden="true">◉</span>
      <h2 v-if="!collapsed">コミュニケーション</h2>
      <button
        class="collapse-button"
        type="button"
        :aria-label="collapsed ? 'コミュニケーションを展開' : 'コミュニケーションを折りたたむ'"
        :aria-expanded="!collapsed"
        @click="emit('update:collapsed', !collapsed)"
      >
        {{ collapsed ? '‹' : '›' }}
      </button>
    </header>

    <template v-if="!collapsed">
      <div class="tabs" role="tablist" aria-label="コミュニケーションの表示">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          type="button"
          role="tab"
          :aria-selected="activeTab === tab.id"
          :class="{ selected: activeTab === tab.id }"
          @click="activeTab = tab.id"
        >
          {{ tab.label }}
        </button>
      </div>

      <label class="project-selector">
        <span>プロジェクト</span>
        <select v-model="selectedProjectId" :disabled="!projects.length">
          <option value="">チーム全体</option>
          <option
            v-for="project in projects"
            :key="project.id"
            :value="String(project.projectId)"
          >
            {{ project.teamName }} / {{ project.name }}
          </option>
        </select>
      </label>

      <p v-if="activeTab === 'chat'" class="preview-notice">
        プレビューモード・他の端末とは未同期
      </p>

      <section
        v-if="activeTab === 'chat'"
        class="tab-content chat-content"
        role="tabpanel"
        aria-label="チャット"
      >
        <div ref="messageList" class="message-list" aria-live="polite">
          <p v-if="!selectedProject" class="empty-state">
            プロジェクトを選択してください。
          </p>
          <p v-else-if="!messages.length" class="empty-state">
            メッセージはありません
          </p>
          <article
            v-for="message in messages"
            :key="message.id"
            class="message"
          >
            <span class="message-avatar" aria-hidden="true">
              <UserAvatar :id="message.authorId">{{ firstCharacter(message.author) }}</UserAvatar>
            </span>
            <div class="message-body">
              <div class="message-meta">
                <strong>{{ message.author }}</strong>
                <time :datetime="message.sentAt">
                  {{ formatTime(message.sentAt) }}
                </time>
              </div>
              <p>{{ message.text }}</p>
            </div>
          </article>
        </div>

        <form class="message-composer" @submit.prevent="sendMessage">
          <button
            class="attach-button"
            type="button"
            disabled
            title="ファイル添付は未実装です"
            aria-label="ファイル添付（未実装）"
          >
            ＋
          </button>
          <textarea
            v-model="draft"
            rows="2"
            placeholder="メッセージを入力..."
            aria-label="メッセージを入力"
            :disabled="!selectedProject"
            @keydown.enter="handleMessageKeydown"
          ></textarea>
          <button
            class="send-button"
            type="submit"
            :disabled="!selectedProject || !draft.trim()"
          >
            送信
          </button>
        </form>
      </section>

      <ActivityPanel v-else class="tab-content" role="tabpanel" :activities="activities" />
    </template>
  </aside>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import ActivityPanel from './ActivityPanel.vue'
import UserAvatar from './UserAvatar.vue'

const props = defineProps({
  authorId: Number,
  activities: {
    type: Array,
    default: () => []
  },
  projects: {
    type: Array,
    default: () => []
  },

  collapsed: {
    type: Boolean,
    default: false
  },
  authorName: {
    type: String,
    default: '自分'
  },

})

const emit = defineEmits(['update:collapsed'])

const tabs = [
  { id: 'chat', label: 'チャット' },
  { id: 'activity', label: 'アクティビティ' }
]

const activeTab = ref('chat')
const selectedProjectId = defineModel('projectId', { type: String, required: true })
const draft = ref('')
const messageList = ref(null)
const messagesByProject = ref({})

const selectedProject = computed(() =>
  props.projects.find(
    project => String(project.projectId) === selectedProjectId.value
  ) || null
)

const messages = computed(() =>
  selectedProject.value
    ? messagesByProject.value[selectedProject.value.id] || []
    : []
)

watch(selectedProject, () => { draft.value = '' })

watch(
  () => [selectedProjectId.value, messages.value.length],
  async () => {
    await nextTick()
    if (messageList.value) {
      messageList.value.scrollTop = messageList.value.scrollHeight
    }
  }
)

function firstCharacter(value) {
  return value?.trim().charAt(0) || '?'
}

function formatTime(value) {
  return new Intl.DateTimeFormat('ja-JP', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  }).format(new Date(value))
}

function handleMessageKeydown(event) {
  if (event.isComposing || event.keyCode === 229) return
  if (!event.shiftKey) {
    event.preventDefault()
    sendMessage()
  }
}

function sendMessage() {
  const text = draft.value.trim()
  const projectId = selectedProject.value?.id
  if (!projectId || !text) return

  const message = {
    id: `${Date.now()}-${Math.random()}`,
    author: props.authorName,
    authorId: props.authorId,
    sentAt: new Date().toISOString(),
    text
  }

  messagesByProject.value = {
    ...messagesByProject.value,
    [projectId]: [...(messagesByProject.value[projectId] || []), message]
  }
  draft.value = ''
}

</script>

<style scoped>
.communication-panel {
  --panel: #FFFFFF;
  --border: #E2E8F0;
  --text: #172033;
  --muted: #64748B;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  overflow: hidden;
  border-left: 1px solid var(--border);
  background: var(--panel);
  color: var(--text);
}

.communication-header {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 54px;
  padding: 0 16px;
  border-bottom: 1px solid var(--border);
}

.communication-header h2 {
  flex: 1;
  min-width: 0;
  margin: 0;
  color: var(--text);
  font-size: 15px;
}

.chat-icon {
  color: #79b8ff;
  font-size: 18px;
}

.collapse-button {
  width: 30px;
  height: 30px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: transparent;
  color: var(--text);
  font-size: 19px;
  cursor: pointer;
}

.collapse-button:hover {
  background: #F1F5F9;
}

.tabs {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  flex-shrink: 0;
  padding: 0 12px;
  border-bottom: 1px solid var(--border);
}

.tabs button {
  min-height: 42px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.tabs button.selected {
  border-bottom-color: #087BFF;
  color: #087BFF;
}

.project-selector {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px 8px;
  color: var(--muted);
  font-size: 11px;
}

.project-selector select {
  width: 100%;
  min-width: 0;
  height: 36px;
  padding: 0 9px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: #FFFFFF;
  color: var(--text);
}

.preview-notice {
  margin: 0 14px 8px;
  color: var(--muted);
  font-size: 10px;
}

.tab-content {
  flex: 1;
  min-height: 0;
}

.chat-content {
  display: flex;
  flex-direction: column;
}

.message-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 12px;
  scrollbar-width: thin;
  scrollbar-color: #CBD5E1 transparent;
}

.empty-state {
  margin: 16px 4px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.message {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  margin: 8px 0;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: #F8FAFC;
}

.message-avatar {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex: 0 0 30px;
  border-radius: 50%;
  background: #E3EFFF;
  color: #087BFF;
  font-size: 12px;
  font-weight: 700;
}

.message-body {
  flex: 1;
  min-width: 0;
}

.message-meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.message-meta strong {
  min-width: 0;
  color: var(--text);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.message-meta time {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10px;
}

.message-body p {
  margin: 5px 0 0;
  color: var(--text);
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.message-composer {
  display: flex;
  align-items: flex-end;
  gap: 7px;
  flex-shrink: 0;
  padding: 10px;
  border-top: 1px solid var(--border);
  background: var(--panel);
}

.attach-button,
.send-button {
  min-height: 36px;
  border-radius: 4px;
  color: var(--text);
}

.attach-button {
  width: 36px;
  border: 1px solid var(--border);
  background: #F8FAFC;
  font-size: 18px;
}

.message-composer textarea {
  flex: 1;
  min-width: 0;
  min-height: 36px;
  max-height: 100px;
  resize: vertical;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: #FFFFFF;
  color: var(--text);
  font: inherit;
  font-size: 12px;
}

.message-composer textarea:focus {
  outline: 1px solid #2f81f7;
}

.message-composer textarea::placeholder {
  color: var(--muted);
}

.send-button {
  padding: 0 10px;
  border: 1px solid #087BFF;
  background: #087BFF;
  color: #FFFFFF;
  cursor: pointer;
}

.send-button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.collapsed {
  align-items: center;
}

.collapsed .communication-header {
  flex-direction: column;
  justify-content: flex-start;
  padding: 12px 6px;
}

.collapsed .collapse-button {
  margin-top: 8px;
}

@media (max-width: 600px) {
  .communication-panel {
    min-height: 420px;
    border-top: 1px solid var(--border);
    border-left: 0;
  }
}
</style>
