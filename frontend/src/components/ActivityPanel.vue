<template>
  <aside class="activity-panel" :class="{ collapsed }">
    <header class="activity-header">
      <div class="activity-heading">
        <span class="activity-mark" aria-hidden="true">◷</span>
        <h2>最近のアクティビティ</h2>
      </div>
      <button type="button" class="view-all-button" @click="showAll = true">
        すべて見る
      </button>
    </header>

    <div v-if="activities.length" class="activity-list">
      <article
        v-for="activity in activities.slice(0, 4)"
        :key="activity.id"
        class="activity-row"
      >
        <span class="activity-icon" :class="activity.type" aria-hidden="true">
          {{ iconFor(activity.type) }}
        </span>
        <div class="activity-copy">
          <strong v-if="activity.userName">{{ activity.userName }}</strong>
          <span>{{ activity.action }}</span>
          <small v-if="activity.target">{{ activity.target }}</small>
          <time :datetime="activity.updatedAt">{{ formatTime(activity.updatedAt) }}</time>
        </div>
      </article>
    </div>
    <p v-else class="activity-empty">
      操作履歴APIは未連携です。取得可能なファイル更新情報のみ表示します。
    </p>

    <div v-if="showAll" class="activity-modal-overlay" @click.self="showAll = false">
      <section class="activity-modal" role="dialog" aria-modal="true" aria-label="すべてのアクティビティ">
        <header>
          <h2>アクティビティ履歴</h2>
          <button type="button" @click="showAll = false" aria-label="閉じる">×</button>
        </header>
        <div v-if="activities.length" class="activity-modal-list">
          <article v-for="activity in activities" :key="`all-${activity.id}`" class="activity-row">
            <span class="activity-icon" :class="activity.type" aria-hidden="true">
              {{ iconFor(activity.type) }}
            </span>
            <div class="activity-copy">
              <strong v-if="activity.userName">{{ activity.userName }}</strong>
              <span>{{ activity.action }}</span>
              <small v-if="activity.target">{{ activity.target }}</small>
              <time :datetime="activity.updatedAt">{{ formatTime(activity.updatedAt) }}</time>
            </div>
          </article>
        </div>
        <p v-else class="activity-empty">取得可能な履歴がありません。</p>
      </section>
    </div>
  </aside>
</template>

<script setup>
import { ref } from 'vue'

defineProps({
  activities: {
    type: Array,
    default: () => []
  },
  collapsed: {
    type: Boolean,
    default: false
  }
})

const showAll = ref(false)

function iconFor(type) {
  if (type === 'file') return 'F'
  if (type === 'taskDone') return '✓'
  if (type === 'taskAdd') return '+'
  if (type === 'member') return 'M'
  if (type === 'message') return '…'
  return '•'
}

function formatTime(value) {
  if (!value) return '日時不明'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '日時不明'
  return new Intl.DateTimeFormat('ja-JP', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  }).format(date)
}
</script>

<style scoped>
.activity-panel {
  display: flex;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  border: 1px solid #E2E8F0;
  border-radius: 8px;
  background: #FFFFFF;
  overflow: hidden;
}

.activity-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 44px;
  padding: 7px 12px;
  border-bottom: 1px solid #E2E8F0;
}

.activity-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.activity-heading h2 {
  margin: 0;
  font-size: 15px;
  color: #172033;
}

.activity-mark {
  color: #087BFF;
  font-size: 16px;
}

.view-all-button,
.activity-modal header button {
  border: 1px solid #E2E8F0;
  border-radius: 5px;
  background: #FFFFFF;
  color: #087BFF;
  cursor: pointer;
}

.view-all-button {
  min-height: 30px;
  padding: 0 8px;
  font-size: 11px;
}

.activity-list {
  min-height: 0;
  overflow: hidden;
  padding: 2px 12px 6px;
}

.activity-row {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  gap: 8px;
  min-height: 42px;
  align-items: start;
  padding: 7px 0;
  border-bottom: 1px solid #E2E8F0;
}

.activity-row:last-child {
  border-bottom: 0;
}

.activity-icon {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border-radius: 6px;
  background: #E3EFFF;
  color: #087BFF;
  font-size: 11px;
  font-weight: 700;
}

.activity-icon.taskDone {
  background: #DCFCE7;
  color: #16A34A;
}

.activity-icon.member {
  background: #F3E8FF;
  color: #7C3AED;
}

.activity-copy {
  min-width: 0;
  display: grid;
  grid-template-columns: auto 1fr auto;
  gap: 4px 6px;
  align-items: baseline;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.activity-copy strong,
.activity-copy span {
  color: #172033;
}

.activity-copy small {
  grid-column: 2;
  color: #64748B;
  font-size: 10px;
}

.activity-copy time {
  grid-column: 3;
  grid-row: 1;
  color: #64748B;
  font-size: 10px;
  white-space: nowrap;
}

.activity-empty {
  margin: 12px;
  color: #64748B;
  font-size: 11px;
  line-height: 1.5;
}

.activity-modal-overlay {
  position: fixed;
  inset: 0;
  z-index: 200;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(15, 23, 42, 0.35);
}

.activity-modal {
  width: min(520px, 100%);
  max-height: 70vh;
  border: 1px solid #E2E8F0;
  border-radius: 8px;
  background: #FFFFFF;
  overflow: hidden;
}

.activity-modal header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 48px;
  padding: 0 14px;
  border-bottom: 1px solid #E2E8F0;
}

.activity-modal header h2 {
  margin: 0;
  font-size: 16px;
}

.activity-modal header button {
  width: 30px;
  height: 30px;
  color: #64748B;
}

.activity-modal-list {
  max-height: calc(70vh - 48px);
  overflow-y: auto;
  padding: 4px 14px 10px;
}
</style>
