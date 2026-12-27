
<template>
  <div class="schedule-page">

    <!-- ヘッダー -->
    <header class="page-header">
      <div>
        <p class="eyebrow">PROJECT MANAGEMENT</p>
        <h1>スケジュール管理</h1>
        <p class="subtitle">
          チーム全体の作業と進捗を管理します。
        </p>
      </div>

      <div class="header-actions">
        <button class="secondary" @click="router.push('/')">
          ホームへ戻る
        </button>

        <button
          class="primary"
          :disabled="busy || !projectId"
          @click="openCreate"
        >
          ＋ タスク追加
        </button>
      </div>
    </header>

    <!-- チーム・プロジェクト選択 -->
    <section class="panel toolbar">
      <label>
        チーム
        <select
          v-model="teamId"
          :disabled="busy"
          @change="loadTeam"
        >
          <option :value="null">選択してください</option>
          <option
            v-for="team in teams"
            :key="team.id"
            :value="team.id"
          >
            {{ team.name }}
          </option>
        </select>
      </label>

      <label>
        プロジェクト
        <select
          v-model="projectId"
          :disabled="busy"
          @change="refreshTasks"
        >
          <option :value="null">選択してください</option>
          <option
            v-for="project in projects"
            :key="project.id"
            :value="project.id"
          >
            {{ project.name }}
          </option>
        </select>
      </label>

      <button
        class="secondary"
        :disabled="busy"
        @click="refreshTasks"
      >
        ↻ 最新情報を取得
      </button>
    </section>

    <p v-if="errorMessage" class="error-message">
      {{ errorMessage }}
    </p>

    <p v-if="busy" class="loading">
      データを取得・処理しています...
    </p>

    <!-- タスク集計 -->
    <section class="summary-grid">
      <div class="summary-card">
        <span>全タスク</span>
        <strong>{{ tasks.length }}</strong>
      </div>

      <div class="summary-card">
        <span>未着手</span>
        <strong class="todo-text">
          {{ countStatus('TODO') }}
        </strong>
      </div>

      <div class="summary-card">
        <span>作業中</span>
        <strong class="working-text">
          {{ countStatus('IN_PROGRESS') }}
        </strong>
      </div>

      <div class="summary-card">
        <span>完了</span>
        <strong class="done-text">
          {{ countStatus('DONE') }}
        </strong>
      </div>
    </section>

    <!-- 全体進捗 -->
    <section class="panel">
      <div class="section-heading">
        <h2>プロジェクト全体の進捗</h2>
        <strong>{{ progress }}%</strong>
      </div>

      <div class="progress-track">
        <div
          class="progress-fill"
          :style="{ width: progress + '%' }"
        ></div>
      </div>

      <p class="muted">
        {{ countStatus('DONE') }} / {{ tasks.length }}
        タスク完了
      </p>
    </section>

    <!-- ガントチャート -->
    <section class="panel">
      <div class="section-heading">
        <h2>プロジェクトスケジュール</h2>

        <label class="checkbox-label">
          <input type="checkbox" v-model="onlyMine" />
          自分の担当作業のみ
        </label>
      </div>

      <div class="calendar-toolbar">
        <button class="secondary" @click="movePeriod(-14)">
          ‹ 前へ
        </button>

        <strong>{{ periodLabel }}</strong>

        <button class="secondary" @click="movePeriod(14)">
          次へ ›
        </button>

        <button class="secondary" @click="goToday">
          今日
        </button>
      </div>

      <div class="gantt-scroll">
        <table class="gantt-table">
          <thead>
            <tr>
              <th class="task-column">タスク名</th>
              <th class="member-column">担当者</th>

              <th
                v-for="day in days"
                :key="day.key"
                :class="{
                  today: day.key === todayKey,
                  weekend: day.weekend
                }"
              >
                {{ day.label }}
              </th>
            </tr>
          </thead>

          <tbody>
            <tr
              v-for="task in visibleTasks"
              :key="task.id"
            >
              <td class="task-column">
                <button
                  class="task-link"
                  :disabled="busy"
                  @click="openEdit(task)"
                >
                  {{ task.title }}
                </button>

                <small>
                  {{ STATUS_LABELS[task.status] || task.status }}
                </small>
              </td>

              <td class="member-column">
                {{ memberName(task.assignee_id) }}
              </td>

              <td
                v-for="day in days"
                :key="day.key"
                class="day-cell"
                :class="{
                  today: day.key === todayKey,
                  weekend: day.weekend
                }"
              >
                <div
                  v-if="isScheduled(task, day.key)"
                  class="gantt-bar"
                  :style="{
                    background: STATUS_COLORS[task.status]
                      || '#94a3b8',
                    borderTopLeftRadius:
                      day.key === task.start_date ? '5px' : '0',
                    borderBottomLeftRadius:
                      day.key === task.start_date ? '5px' : '0',
                    borderTopRightRadius:
                      day.key === task.due_date ? '5px' : '0',
                    borderBottomRightRadius:
                      day.key === task.due_date ? '5px' : '0'
                  }"
                  :title="task.title"
                ></div>
              </td>
            </tr>

            <tr v-if="visibleTasks.length === 0">
              <td :colspan="days.length + 2" class="empty">
                表示するタスクがありません。
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="legend">
        <span
          v-for="(label, status) in STATUS_LABELS"
          :key="status"
        >
          <i
            :style="{ background: STATUS_COLORS[status] }"
          ></i>
          {{ label }}
        </span>
      </div>
    </section>

    <!-- メンバー別進捗 -->
    <section class="panel">
      <h2>メンバー別進捗状況</h2>

      <div
        v-for="member in members"
        :key="member.user_id"
        class="member-progress"
      >
        <div class="section-heading">
          <strong>{{ member.name || member.email }}</strong>

          <span>
            {{ memberTasks(member.user_id).filter(
              task => task.status === 'DONE'
            ).length }}
            /
            {{ memberTasks(member.user_id).length }} 件
            （{{ memberProgress(member.user_id) }}%）
          </span>
        </div>

        <div class="progress-track">
          <div
            class="progress-fill"
            :style="{
              width: memberProgress(member.user_id) + '%'
            }"
          ></div>
        </div>
      </div>

      <p v-if="!members.length" class="muted">
        メンバー情報がありません。
      </p>
    </section>

    <!-- タスク一覧 -->
    <section class="panel">
      <h2>タスク一覧</h2>

      <div class="table-scroll">
        <table class="task-table">
          <thead>
            <tr>
              <th>タスク名</th>
              <th>担当者</th>
              <th>開始日</th>
              <th>終了予定日</th>
              <th>状態</th>
              <th>操作</th>
            </tr>
          </thead>

          <tbody>
            <tr
              v-for="task in visibleTasks"
              :key="task.id"
            >
              <td>{{ task.title }}</td>
              <td>{{ memberName(task.assignee_id) }}</td>
              <td>{{ task.start_date || '未設定' }}</td>
              <td>{{ task.due_date || '未設定' }}</td>
              <td>
                <span
                  class="status-badge"
                  :style="{
                    color: STATUS_COLORS[task.status]
                  }"
                >
                  {{ STATUS_LABELS[task.status] || task.status }}
                </span>
              </td>

              <td class="row-actions">
                <button
                  class="secondary"
                  :disabled="busy"
                  @click="openEdit(task)"
                >
                  編集
                </button>

                <button
                  class="danger"
                  :disabled="busy"
                  @click="removeTask(task)"
                >
                  削除
                </button>
              </td>
            </tr>

            <tr v-if="!visibleTasks.length">
              <td colspan="6" class="empty">
                タスクが登録されていません。
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- タスク追加・編集フォーム -->
    <div
      v-if="showForm"
      class="modal-overlay"
      @click.self="closeForm"
    >
      <section
        class="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="task-form-title"
      >
        <div class="section-heading">
          <h2 id="task-form-title">
            {{ editingId ? 'タスク編集' : 'タスク追加' }}
          </h2>

          <button
            class="secondary"
            :disabled="busy"
            @click="closeForm"
          >
            ×
          </button>
        </div>

        <form @submit.prevent="saveTask">
          <label>
            タスク名
            <input
              v-model.trim="form.title"
              required
              maxlength="200"
              placeholder="例：ホーム画面の作成"
            />
          </label>

          <label>
            作業内容
            <textarea
              v-model.trim="form.description"
              rows="3"
              placeholder="作業内容を入力"
            ></textarea>
          </label>

          <label>
            担当者
            <select v-model="form.assignee_id">
              <option :value="null">未割り当て</option>

              <option
                v-for="member in members"
                :key="member.user_id"
                :value="member.user_id"
              >
                {{ member.name || member.email }}
              </option>
            </select>
          </label>

          <div class="date-fields">
            <label>
              開始日
              <input
                v-model="form.start_date"
                type="date"
                required
              />
            </label>

            <label>
              終了予定日
              <input
                v-model="form.due_date"
                type="date"
                :min="form.start_date"
                required
              />
            </label>
          </div>

          <label>
            進捗状況
            <select v-model="form.status">
              <option value="TODO">未着手</option>
              <option value="IN_PROGRESS">作業中</option>
              <option value="DONE">完了</option>
            </select>
          </label>

          <p v-if="formError" class="error-message">
            {{ formError }}
          </p>

          <div class="modal-actions">
            <button
              type="button"
              class="secondary"
              :disabled="busy"
              @click="closeForm"
            >
              キャンセル
            </button>

            <button
              type="submit"
              class="primary"
              :disabled="busy"
            >
              {{ busy ? '処理中...' : '保存する' }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'

import {
  getCurrentUser,
  getTeams,
  getProjects,
  getMembers,
  getTasks,
  createTask,
  updateTask,
  deleteTask,
  filterMyTasks,
  calculateProgress,
  STATUS_LABELS,
  STATUS_COLORS
} from '../services/taskApi'

const router = useRouter()
const route = useRoute()

// APIから取得するデータ
const currentUser = ref(null)
const teams = ref([])
const projects = ref([])
const members = ref([])
const tasks = ref([])

// 選択中のチーム・プロジェクト
const teamId = ref(null)
const projectId = ref(null)

// 画面の状態
const busy = ref(false)
const errorMessage = ref('')
const formError = ref('')
const onlyMine = ref(false)

// タスク編集フォーム
const showForm = ref(false)
const editingId = ref(null)

// 日付をYYYY-MM-DD形式に変換
function dateKey(date) {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')

  return `${year}-${month}-${day}`
}

const todayKey = dateKey(new Date())

// ガントチャートの表示開始日
const periodStart = ref(new Date())
const displayDays = 14

function emptyForm() {
  return {
    title: '',
    description: '',
    assignee_id: null,
    start_date: todayKey,
    due_date: todayKey,
    status: 'TODO'
  }
}

const form = ref(emptyForm())

// ガントチャートの日付一覧
const days = computed(() => {
  return Array.from({ length: displayDays }, (_, index) => {
    const date = new Date(periodStart.value)

    date.setDate(date.getDate() + index)

    return {
      key: dateKey(date),
      label: `${date.getMonth() + 1}/${date.getDate()}`,
      weekend: date.getDay() === 0 || date.getDay() === 6
    }
  })
})

// 表示期間
const periodLabel = computed(() => {
  const first = days.value[0]
  const last = days.value[days.value.length - 1]

  return `${first.key} ～ ${last.key}`
})

// 表示期間を移動
function movePeriod(amount) {
  const date = new Date(periodStart.value)

  date.setDate(date.getDate() + amount)

  periodStart.value = date
}

function goToday() {
  periodStart.value = new Date()
}

// 表示するタスク
const visibleTasks = computed(() => {
  if (!onlyMine.value) {
    return tasks.value
  }

  return filterMyTasks(
    tasks.value,
    currentUser.value?.id
  )
})

// プロジェクト全体の進捗
const progress = computed(() => {
  return calculateProgress(tasks.value)
})

function countStatus(status) {
  return tasks.value.filter(
    task => task.status === status
  ).length
}

// メンバー名を取得
function memberName(userId) {
  if (userId == null) {
    return '未割り当て'
  }

  const member = members.value.find(
    item => String(item.user_id) === String(userId)
  )

  return member?.name ||
    member?.email ||
    `ユーザー ${userId}`
}

// メンバーごとのタスク
function memberTasks(userId) {
  return filterMyTasks(tasks.value, userId)
}

function memberProgress(userId) {
  return calculateProgress(memberTasks(userId))
}

// 指定した日付が作業期間に含まれるか
function isScheduled(task, day) {
  return Boolean(
    task.start_date &&
    task.due_date &&
    task.start_date <= day &&
    day <= task.due_date
  )
}

// タスク一覧を取得する内部処理
async function fetchTasks() {
  if (!teamId.value || !projectId.value) {
    tasks.value = []
    return
  }

  const result = await getTasks(
    teamId.value,
    projectId.value
  )

  // 選択中のプロジェクトだけを表示
  tasks.value = result.filter(
    task => String(task.project_id) ===
      String(projectId.value)
  )
}

// チーム情報を取得する内部処理
async function fetchTeam(initialProjectId) {
  projects.value = []
  members.value = []
  tasks.value = []
  projectId.value = null

  if (!teamId.value) return

  const [projectList, memberList] = await Promise.all([
    getProjects(teamId.value),
    getMembers(teamId.value)
  ])

  projects.value = projectList
  members.value = memberList

  projectId.value = projects.value.find(project => String(project.id) === initialProjectId)?.id
    ?? projects.value[0]?.id ?? null

  await fetchTasks()
}

// 初回読み込み
async function initialize() {
  busy.value = true
  errorMessage.value = ''

  try {
    currentUser.value = await getCurrentUser()
    teams.value = await getTeams()

    const query = route.query
    teamId.value = teams.value.find(team => String(team.id) === query.teamId)?.id
      ?? teams.value[0]?.id ?? null
    if (query.today === '1') goToday()
    await fetchTeam(query.projectId)
    if (query.taskId && String(teamId.value) === query.teamId && String(projectId.value) === query.projectId) {
      const task = tasks.value.find(item => String(item.id) === query.taskId)
      busy.value = false
      if (task) openEdit(task)
      else errorMessage.value = '指定されたタスクを表示できません。'
    }
  } catch (error) {
    console.error(error)
    errorMessage.value = error.message
  } finally {
    busy.value = false
  }
}

// チーム切り替え
async function loadTeam() {
  busy.value = true
  errorMessage.value = ''

  try {
    await fetchTeam()
  } catch (error) {
    console.error(error)
    errorMessage.value = error.message
  } finally {
    busy.value = false
  }
}

// タスク一覧の再取得
async function refreshTasks() {
  if (busy.value) return

  busy.value = true
  errorMessage.value = ''
  tasks.value = []

  try {
    await fetchTasks()
  } catch (error) {
    console.error(error)
    errorMessage.value = error.message
  } finally {
    busy.value = false
  }
}

// 新規タスク追加
function openCreate() {
  if (!projectId.value || busy.value) return

  editingId.value = null
  form.value = emptyForm()
  formError.value = ''
  showForm.value = true
}

// タスク編集
function openEdit(task) {
  if (busy.value) return

  editingId.value = task.id

  form.value = {
    title: task.title,
    description: task.description || '',
    assignee_id: task.assignee_id ?? null,
    start_date: task.start_date || '',
    due_date: task.due_date || '',
    status: task.status
  }

  formError.value = ''
  showForm.value = true
}

// フォームを閉じる
function closeForm() {
  if (busy.value) return

  showForm.value = false
  formError.value = ''
}

// タスクをデータベースに保存
async function saveTask() {
  if (busy.value || !projectId.value) return

  formError.value = ''
  errorMessage.value = ''

  if (!form.value.title.trim()) {
    formError.value = 'タスク名を入力してください。'
    return
  }

  if (!form.value.start_date || !form.value.due_date) {
    formError.value = '作業期間を入力してください。'
    return
  }

  if (form.value.start_date > form.value.due_date) {
    formError.value =
      '終了予定日は開始日以降に設定してください。'
    return
  }

  busy.value = true

  const payload = {
    title: form.value.title.trim(),
    description: form.value.description.trim() || null,
    assignee_id: form.value.assignee_id,
    start_date: form.value.start_date,
    due_date: form.value.due_date,
    status: form.value.status,
    project_id: projectId.value
  }

  try {
    if (editingId.value !== null) {
      await updateTask(
        teamId.value,
        editingId.value,
        payload
      )
    } else {
      await createTask(teamId.value, payload)
    }

    showForm.value = false

    // 保存した作業の開始日を表示
    const [year, month, day] =
      payload.start_date.split('-').map(Number)

    periodStart.value = new Date(year, month - 1, day)

    try {
      await fetchTasks()
    } catch (error) {
      errorMessage.value =
        '保存は完了しましたが、再取得に失敗しました。'
    }
  } catch (error) {
    console.error(error)
    formError.value = error.message
  } finally {
    busy.value = false
  }
}

// タスク削除
async function removeTask(task) {
  if (busy.value) return

  if (!window.confirm(`「${task.title}」を削除しますか？`)) {
    return
  }

  busy.value = true
  errorMessage.value = ''

  try {
    await deleteTask(teamId.value, task.id)

    tasks.value = tasks.value.filter(
      item => item.id !== task.id
    )

    await fetchTasks()
  } catch (error) {
    console.error(error)
    errorMessage.value = error.message
  } finally {
    busy.value = false
  }
}

onMounted(initialize)
</script>

<style scoped>
.schedule-page {
  min-height: 100vh;
  height: 100vh;
  box-sizing: border-box;
  overflow-y: auto;
  padding: 28px;
  background: #f1f5f9;
  color: #1e293b;
  font-family: Arial, sans-serif;
}

.schedule-page * {
  box-sizing: border-box;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 24px;
}

.eyebrow {
  color: #2563eb;
  font-size: 11px;
  font-weight: bold;
  letter-spacing: 2px;
  margin: 0 0 8px;
}

h1 {
  font-size: 28px;
  margin: 0;
}

h2 {
  font-size: 17px;
  margin: 0 0 16px;
}

.subtitle,
.muted {
  font-size: 13px;
  color: #64748b;
}

.header-actions,
.row-actions,
.modal-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

button {
  padding: 10px 15px;
  border-radius: 7px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.primary {
  background: #2563eb;
  border: 1px solid #2563eb;
  color: white;
}

.primary:hover:not(:disabled) {
  background: #1d4ed8;
}

.secondary {
  background: white;
  border: 1px solid #cbd5e1;
  color: #475569;
}

.secondary:hover:not(:disabled) {
  background: #f1f5f9;
}

.danger {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #dc2626;
}

.panel {
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 22px;
  margin-bottom: 20px;
  box-shadow: 0 2px 6px rgba(15, 23, 42, 0.03);
}

.toolbar {
  display: flex;
  align-items: flex-end;
  gap: 18px;
  flex-wrap: wrap;
}

label {
  display: flex;
  flex-direction: column;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: #475569;
}

.toolbar label {
  flex: 1;
  min-width: 180px;
}

input,
select,
textarea {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid #cbd5e1;
  border-radius: 7px;
  background: white;
  color: #1e293b;
  font: inherit;
}

textarea {
  resize: vertical;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 16px;
  margin-bottom: 20px;
}

.summary-card {
  padding: 20px;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
}

.summary-card span {
  display: block;
  color: #64748b;
  font-size: 13px;
  margin-bottom: 12px;
}

.summary-card strong {
  font-size: 32px;
}

.todo-text {
  color: #64748b;
}

.working-text {
  color: #2563eb;
}

.done-text {
  color: #16a34a;
}

.section-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.section-heading h2 {
  margin: 0;
}

.progress-track {
  height: 12px;
  border-radius: 20px;
  overflow: hidden;
  background: #e2e8f0;
}

.progress-fill {
  height: 100%;
  border-radius: 20px;
  background: #16a34a;
  transition: width 0.3s;
}

.checkbox-label {
  flex-direction: row;
  align-items: center;
}

.checkbox-label input {
  width: auto;
}

.calendar-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin: 20px 0;
  font-size: 13px;
}

.gantt-scroll,
.table-scroll {
  overflow-x: auto;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

th,
td {
  border: 1px solid #e2e8f0;
  padding: 12px;
  text-align: left;
}

th {
  background: #f8fafc;
  color: #475569;
}

.gantt-table {
  table-layout: fixed;
  min-width: 1050px;
}

.gantt-table th {
  text-align: center;
  width: 48px;
  padding: 10px 4px;
}

.gantt-table .task-column {
  width: 210px;
  text-align: left;
  padding: 12px;
}

.gantt-table .member-column {
  width: 140px;
  overflow-wrap: anywhere;
}

.task-column small {
  display: block;
  margin-top: 5px;
  color: #64748b;
}

.task-link {
  background: transparent;
  border: none;
  color: #2563eb;
  padding: 0;
  text-align: left;
  white-space: normal;
  overflow-wrap: anywhere;
}

.day-cell {
  padding: 0;
  height: 54px;
}

.gantt-bar {
  width: 100%;
  height: 23px;
}

.weekend {
  background: #f8fafc;
}

.today {
  background: #eff6ff;
  border-left: 2px solid #ef4444;
}

.legend {
  display: flex;
  gap: 20px;
  flex-wrap: wrap;
  margin-top: 18px;
  font-size: 12px;
  color: #64748b;
}

.legend span {
  display: flex;
  align-items: center;
  gap: 6px;
}

.legend i {
  display: inline-block;
  width: 12px;
  height: 12px;
  border-radius: 3px;
}

.member-progress {
  padding: 14px 0;
  border-bottom: 1px solid #f1f5f9;
}

.member-progress span {
  font-size: 13px;
  color: #64748b;
}

.task-table {
  min-width: 800px;
}

.status-badge {
  font-weight: bold;
}

.empty {
  padding: 30px;
  text-align: center;
  color: #64748b;
}

.error-message {
  padding: 12px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  border-radius: 7px;
  color: #dc2626;
  font-size: 13px;
  white-space: pre-line;
}

.loading {
  color: #2563eb;
  font-size: 13px;
}

.modal-overlay {
  position: fixed;
  inset: 0;
  z-index: 1000;
  background: rgba(15, 23, 42, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.modal {
  width: min(100%, 520px);
  max-height: 90vh;
  overflow-y: auto;
  background: white;
  border-radius: 14px;
  padding: 25px;
  box-shadow: 0 20px 50px rgba(15, 23, 42, 0.2);
}

.modal form {
  display: flex;
  flex-direction: column;
  gap: 17px;
}

.date-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.modal-actions {
  justify-content: flex-end;
  margin-top: 8px;
}

@media (max-width: 800px) {
  .schedule-page {
    padding: 15px;
  }

  .page-header {
    flex-direction: column;
    align-items: flex-start;
  }

  .summary-grid {
    grid-template-columns: repeat(2, 1fr);
  }

  .panel {
    padding: 15px;
  }

  .section-heading {
    flex-wrap: wrap;
  }
}

@media (max-width: 480px) {
  .date-fields {
    grid-template-columns: 1fr;
  }
}
</style>
