<template>
  <div class="schedule-app">
    <div v-if="toast" class="toast">{{ toast }}</div>

    <div v-if="currentPage === 'home'" class="home-page">
      <aside class="side-panel">
        <div class="date-row">
          <span>{{ todayLabel }}</span>
          <button type="button" @click="showToast('日付表示・カレンダー設定を開きます')">その他</button>
        </div>

        <button type="button" class="card deadline-card" @click="openSchedule('dashboard')">
          <span class="deadline-dot"></span>
          <strong>期限が最も近いもの</strong>
          <span>{{ nearestDeadlineLabel }}</span>
          <span>{{ nearestProjectLabel }}</span>
          <span>{{ nearestTaskLabel }}</span>
        </button>

        <button type="button" class="card" @click="openSchedule('input')">
          <strong>期限が近いプロジェクト</strong>
          <small>プロジェクトの進捗を確認</small>
        </button>

        <button type="button" class="card" @click="openSchedule('dashboard')">
          <strong>プロジェクト一覧</strong>
          <small>参加中のプロジェクトを確認（{{ projects.length }}件登録中）</small>
        </button>

        <button type="button" class="card editor-card" @click="showToast('コードエディタ環境を起動しています...')">
          <strong>エディタへ</strong>
          <small>コードの作成・編集</small>
        </button>

        <button type="button" class="settings-button" @click="showToast('ワークスペース設定を開きます')">設定</button>
      </aside>

      <main class="main-panel">
        <header class="home-header">
          <div>
            <h1>ホーム</h1>
            <p>チーム開発ワークスペース</p>
          </div>
          <button type="button" @click="showToast('ワークスペース切替メニューを表示します')">ワークスペース</button>
        </header>

        <section class="recent-project">
          <div class="recent-heading">
            <span>最近のプロジェクト</span>
            <span class="editing-badge">● 編集中</span>
          </div>
          <h2>{{ recentTitle }}</h2>
          <p class="muted">最後に編集したプロジェクト</p>
          <div class="meta-row"><span>最終編集</span><strong>{{ lastEdited }}</strong></div>

          <div class="member-heading">
            <div><h3>プロジェクトメンバー</h3><p>このプロジェクトに参加しているメンバー</p></div>
            <span>{{ members.length }}人</span>
          </div>
          <div class="member-list">
            <div v-for="member in members" :key="member.name" class="member">
              <span class="avatar" :style="{ backgroundColor: member.color }">{{ member.name.charAt(0) }}</span>
              <div><strong>{{ member.name }}</strong><small>{{ member.role }}</small></div>
            </div>
          </div>
        </section>
      </main>

      <aside class="communication-panel">
        <h2>コミュニケーション</h2>
        <p>{{ nearestProjectLabel }}</p>
        <div class="communication-box">
          <div v-if="comments.length === 0" class="muted">メッセージはまだありません</div>
          <div v-for="comment in comments" :key="comment.id" class="comment">
            <div><strong>{{ comment.author }}</strong><small>{{ comment.time }}</small></div>
            <p>{{ comment.text }}</p>
          </div>
        </div>
        <form @submit.prevent="addComment">
          <input v-model="commentText" type="text" placeholder="メッセージを入力..." />
          <button type="submit">送信</button>
        </form>
        <div class="meta-row"><span>最終変更</span><strong>{{ commentUpdated }}</strong></div>
        <div class="meta-row"><span>変更者</span><strong>{{ commentEditor }}</strong></div>
      </aside>
    </div>

    <div v-else class="schedule-page">
      <header class="schedule-header">
        <button type="button" class="back-button" @click="openHome">← ホームに戻る</button>
        <strong class="brand">作業時間・工数分析</strong>
        <nav>
          <button type="button" :class="{ active: activeTab === 'input' }" @click="switchTab('input')">
            ① データ入力 <span>{{ projects.length }}</span>
          </button>
          <button type="button" :class="{ active: activeTab === 'dashboard' }" @click="switchTab('dashboard')">
            ② 分析ダッシュボード
          </button>
        </nav>
      </header>

      <main class="schedule-content">
        <section v-if="activeTab === 'input'" class="input-view">
          <div class="panel">
            <div class="panel-heading">
              <h2>{{ editId === null ? '新規プロジェクト入力' : 'プロジェクト情報の編集' }}</h2>
              <small>入力した期限日はホーム画面の「期限が最も近いもの」に反映されます</small>
            </div>

            <form @submit.prevent="saveProject" class="project-form">
              <label>担当者 *<input v-model="form.assignee" required placeholder="例: 伊藤"></label>
              <label>プロジェクト名 *<input v-model="form.projectName" required placeholder="例: Webサイト改修"></label>
              <label>作業種別 *<input v-model="form.category" required list="category-options" placeholder="例: システム改修"></label>
              <datalist id="category-options">
                <option value="システム改修"></option>
                <option value="クローラ"></option>
                <option value="UI/UXデザイン"></option>
                <option value="商品調査"></option>
                <option value="データ分析"></option>
                <option value="テスト・検証"></option>
              </datalist>
              <label>タスク内容（任意）<input v-model="form.taskName" placeholder="例: 画面表示エラーの解決方法"></label>
              <label>開始年月日 *<input v-model="form.startDate" type="date" required></label>
              <label>期限日 *<input v-model="form.deadline" type="date" required></label>
              <label>予定工数（人日） *<input v-model.number="form.plannedDays" type="number" min="0.5" step="0.5" required></label>
              <label>実作業工数（人日） *<input v-model.number="form.actualDays" type="number" min="0" step="0.5" required></label>
              <div class="form-actions">
                <button type="button" class="secondary" @click="resetForm">クリア</button>
                <button type="submit" class="primary">{{ editId === null ? '追加する' : '更新する' }}</button>
              </div>
            </form>
          </div>

          <div class="panel">
            <div class="panel-heading">
              <div><h2>登録済みデータ一覧</h2><small>登録したプロジェクトの編集・削除が行えます</small></div>
              <button type="button" class="success" @click="switchTab('dashboard')">分析ダッシュボードを表示 →</button>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr><th>担当者</th><th>プロジェクト名</th><th>作業種別</th><th>開始日</th><th>期限日</th><th>予定工数</th><th>実作業</th><th>超過ステータス</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-if="projects.length === 0"><td colspan="9" class="empty">まだプロジェクトが登録されていません。</td></tr>
                  <tr v-for="project in projects" :key="project.id">
                    <td>{{ project.assignee }}</td><td>{{ project.projectName }}</td><td>{{ project.category }}</td>
                    <td>{{ project.startDate }}</td><td class="deadline">{{ project.deadline }}</td>
                    <td>{{ project.plannedDays }}人日</td>
                    <td :class="{ over: project.actualDays > project.plannedDays }">{{ project.actualDays }}人日</td>
                    <td><span :class="project.actualDays > project.plannedDays ? 'status over-status' : 'status ok-status'">{{ project.actualDays > project.plannedDays ? '工数超過' : '順調' }}</span></td>
                    <td class="actions"><button type="button" @click="editProject(project)">編集</button><button type="button" class="delete" @click="deleteProject(project.id)">削除</button></td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <section v-else class="dashboard-view">
          <div v-if="projects.length === 0" class="panel empty-dashboard">
            <div class="chart-icon">▥</div><h2>データがありません</h2>
            <p>「① データ入力」画面からプロジェクトを追加すると、分析結果が表示されます。</p>
            <button type="button" class="primary" @click="switchTab('input')">データ入力画面へ行く</button>
          </div>

          <template v-else>
            <div class="panel">
              <div class="panel-heading">
                <div><h2>工数オーバープロジェクト</h2><small>超過件数: {{ overBudgetCount }}件 / 全{{ projects.length }}件</small></div>
                <button type="button" class="link" @click="switchTab('input')">+ データを追加・編集する</button>
              </div>
              <canvas ref="overChart"></canvas>
            </div>
            <div class="chart-grid">
              <div class="panel"><h2>工数管理表</h2><small>開始日と実作業期間のスケジュール</small><canvas ref="ganttChart"></canvas></div>
              <div class="panel"><h2>作業種別工数</h2><small>作業種別ごとの合計実作業工数（人日）</small><canvas ref="categoryChart"></canvas></div>
            </div>
          </template>
        </section>
      </main>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'

const currentPage = ref('schedule')
const activeTab = ref('input')
const projects = ref([])
const comments = ref([])
const commentText = ref('')
const toast = ref('')
const editId = ref(null)
const lastEdited = ref('未登録')
const recentTitle = ref('画面表示エラーの解決方法')
const commentUpdated = ref('○○時間前')
const commentEditor = ref('○○')
let toastTimer = null

const form = reactive({
  assignee: '', projectName: '', category: '', taskName: '',
  startDate: '', deadline: '', plannedDays: null, actualDays: null
})

const members = [
  { name: '伊藤', role: '管理者', color: '#2563eb' },
  { name: '田中', role: 'メンバー', color: '#0d9488' },
  { name: '佐藤', role: 'メンバー', color: '#9333ea' }
]

const todayLabel = computed(() => {
  const now = new Date()
  const weekdays = ['日曜日', '月曜日', '火曜日', '水曜日', '木曜日', '金曜日', '土曜日']
  return `今日：${now.getFullYear()}年${now.getMonth() + 1}月${now.getDate()}日${weekdays[now.getDay()]}`
})

const nearestProject = computed(() => {
  if (projects.value.length === 0) return null
  return [...projects.value].sort((a, b) => new Date(a.deadline) - new Date(b.deadline))[0]
})
const nearestDeadlineLabel = computed(() => {
  if (!nearestProject.value) return '○月○日期限'
  const date = new Date(nearestProject.value.deadline)
  return `${date.getMonth() + 1}月${date.getDate()}日期限`
})
const nearestProjectLabel = computed(() => `プロジェクト：${nearestProject.value?.projectName || '未登録'}`)
const nearestTaskLabel = computed(() => nearestProject.value?.taskName || nearestProject.value?.category || '画面表示エラーの解決方法')
const overBudgetCount = computed(() => projects.value.filter(project => project.actualDays > project.plannedDays).length)

const overChart = ref(null)
const ganttChart = ref(null)
const categoryChart = ref(null)
const chartInstances = []

function showToast(message) {
  toast.value = message
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { toast.value = '' }, 2600)
}

function openSchedule(tab) {
  currentPage.value = 'schedule'
  activeTab.value = tab
  window.scrollTo({ top: 0, behavior: 'smooth' })
}
function openHome() {
  currentPage.value = 'home'
  window.scrollTo({ top: 0, behavior: 'smooth' })
}
function switchTab(tab) {
  activeTab.value = tab
  if (tab === 'dashboard') nextTick(renderCharts)
}

function resetForm() {
  Object.assign(form, { assignee: '', projectName: '', category: '', taskName: '', startDate: '', deadline: '', plannedDays: null, actualDays: null })
  editId.value = null
}

function saveProject() {
  const item = {
    id: editId.value ?? Date.now(),
    assignee: form.assignee.trim(),
    projectName: form.projectName.trim(),
    category: form.category.trim(),
    taskName: form.taskName.trim(),
    startDate: form.startDate,
    deadline: form.deadline,
    plannedDays: Number(form.plannedDays),
    actualDays: Number(form.actualDays)
  }
  if (editId.value !== null) {
    projects.value = projects.value.map(project => project.id === editId.value ? item : project)
    showToast('プロジェクト情報を更新しました')
  } else {
    projects.value.push(item)
    showToast('プロジェクトを追加しました（ホーム画面にも反映されます）')
  }
  const now = new Date()
  lastEdited.value = `${now.getFullYear()}年${now.getMonth() + 1}月${now.getDate()}日`
  recentTitle.value = item.taskName || item.projectName
  commentUpdated.value = 'たった今'
  commentEditor.value = item.assignee
  resetForm()
}

function editProject(project) {
  editId.value = project.id
  Object.assign(form, project)
  document.querySelector('.project-form')?.scrollIntoView({ behavior: 'smooth' })
}

function deleteProject(id) {
  projects.value = projects.value.filter(project => project.id !== id)
  showToast('プロジェクトを削除しました')
}

function addComment() {
  const text = commentText.value.trim()
  if (!text) return
  const now = new Date()
  comments.value.push({
    id: Date.now(),
    author: '伊藤',
    text,
    time: `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`
  })
  commentText.value = ''
  commentUpdated.value = 'たった今'
  commentEditor.value = '伊藤'
}

function loadChart() {
  if (window.Chart) return Promise.resolve(window.Chart)
  return new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://cdn.jsdelivr.net/npm/chart.js'
    script.onload = () => resolve(window.Chart)
    script.onerror = reject
    document.head.appendChild(script)
  })
}

async function renderCharts() {
  if (projects.value.length === 0) return
  let Chart
  try {
    Chart = await loadChart()
  } catch {
    return
  }
  chartInstances.splice(0).forEach(chart => chart.destroy())
  await nextTick()

  if (overChart.value) {
    chartInstances.push(new Chart(overChart.value, {
      type: 'bar',
      data: {
        labels: projects.value.map(project => `${project.assignee} (${project.projectName})`),
        datasets: [
          { label: '予定工数（人日）', data: projects.value.map(project => project.plannedDays), backgroundColor: '#94a3b8' },
          { label: '実作業（人日）', data: projects.value.map(project => project.actualDays), backgroundColor: projects.value.map(project => project.actualDays > project.plannedDays ? '#e74c3c' : '#e67e22') }
        ]
      },
      options: { indexAxis: 'y', responsive: true, maintainAspectRatio: false, scales: { x: { beginAtZero: true } } }
    }))
  }
  if (ganttChart.value) {
    chartInstances.push(new Chart(ganttChart.value, {
      type: 'bar',
      data: {
        labels: projects.value.map(project => `${project.projectName} (${project.assignee})`),
        datasets: [{ label: '実作業期間（人日換算）', data: projects.value.map(project => project.actualDays), backgroundColor: projects.value.map(project => project.actualDays > project.plannedDays ? '#e74c3c' : '#209ce4') }]
      },
      options: { indexAxis: 'y', responsive: true, maintainAspectRatio: false, scales: { x: { beginAtZero: true } } }
    }))
  }
  if (categoryChart.value) {
    const totals = {}
    projects.value.forEach(project => { totals[project.category] = (totals[project.category] || 0) + project.actualDays })
    chartInstances.push(new Chart(categoryChart.value, {
      type: 'bar',
      data: { labels: Object.keys(totals), datasets: [{ label: '合計実作業工数（人日）', data: Object.values(totals), backgroundColor: '#4385be' }] },
      options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } }
    }))
  }
}

watch(activeTab, tab => { if (tab === 'dashboard') nextTick(renderCharts) })
onMounted(() => {
  if (activeTab.value === 'dashboard') renderCharts()
})
</script>

<style scoped>
.schedule-app { min-height: 100vh; background: #f8fafc; color: #1e293b; font-family: Inter, 'Noto Sans JP', sans-serif; }
.toast { position: fixed; right: 20px; bottom: 20px; z-index: 100; background: #1e293b; color: white; border-radius: 8px; padding: 12px 16px; font-size: 13px; box-shadow: 0 8px 20px #64748b55; }
.home-page { min-height: 100vh; display: grid; grid-template-columns: 4fr 4fr 4fr; max-width: 1440px; margin: auto; border-inline: 1px solid #e2e8f0; background: white; }
.side-panel, .communication-panel { padding: 24px; border-right: 1px solid #e2e8f0; }
.communication-panel { border-right: 0; }
.main-panel { padding: 24px; border-right: 1px solid #e2e8f0; }
.date-row { display: flex; border: 1px solid #cbd5e1; border-radius: 8px; margin-bottom: 16px; }
.date-row span { flex: 1; padding: 10px; text-align: center; }
.date-row button { border: 0; border-left: 1px solid #cbd5e1; padding: 10px 16px; background: #f1f5f9; }
.card { width: 100%; min-height: 86px; margin-bottom: 12px; border: 1px solid #cbd5e1; border-radius: 12px; background: white; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px; cursor: pointer; }
.deadline-card { background: #edf5fd; border-color: #bae6fd; }
.deadline-dot { width: 8px; height: 8px; border-radius: 50%; background: #0ea5e9; }
.editor-card { width: 80%; background: #d8e9fc; }
.settings-button { margin-top: 32px; border: 1px solid #cbd5e1; border-radius: 8px; background: #f8fafc; padding: 9px 20px; }
.home-header { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 24px; }
.home-header h1 { margin: 0; font-size: 28px; }
.home-header p, .member-heading p { color: #94a3b8; font-size: 12px; }
.home-header button { border: 1px solid #cbd5e1; border-radius: 8px; background: #f1f5f9; padding: 10px 14px; }
.recent-project { border: 1px solid #e2e8f0; border-radius: 16px; padding: 20px; min-height: 520px; }
.recent-heading { display: flex; justify-content: space-between; color: #64748b; font-size: 12px; }
.editing-badge { background: #d1fae5; color: #047857; border-radius: 999px; padding: 5px 10px; }
.recent-project h2 { text-align: center; margin: 28px 0 6px; }
.muted { text-align: center; color: #94a3b8; font-size: 12px; }
.meta-row { display: flex; justify-content: space-between; border-bottom: 1px solid #f1f5f9; padding: 12px 0; font-size: 12px; }
.member-heading { display: flex; justify-content: space-between; margin-top: 18px; }
.member-heading h3 { margin: 0; }
.member-heading span { background: #dbeafe; color: #0369a1; border-radius: 999px; height: fit-content; padding: 5px 10px; }
.member-list { display: grid; gap: 8px; margin-top: 12px; }
.member { display: flex; gap: 12px; align-items: center; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px; }
.avatar { width: 40px; height: 40px; border-radius: 50%; color: white; display: grid; place-items: center; }
.member div { display: grid; }
.member small { color: #94a3b8; }
.communication-box { min-height: 240px; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px; }
.communication-panel form { display: flex; gap: 8px; margin-top: 10px; }
.communication-panel input { flex: 1; border: 1px solid #cbd5e1; border-radius: 8px; padding: 8px; }
.communication-panel form button { border: 0; border-radius: 8px; background: #4385be; color: white; }
.comment { border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px; margin-bottom: 8px; }
.comment div { display: flex; justify-content: space-between; font-size: 11px; }
.comment p { margin: 6px 0 0; font-size: 12px; }
.schedule-page { min-height: 100vh; background: #f5f7fa; }
.schedule-header { position: sticky; top: 0; z-index: 20; min-height: 64px; padding: 10px 32px; background: white; border-bottom: 2px solid #2b3a4a; display: flex; align-items: center; gap: 24px; }
.schedule-header nav { margin-left: auto; display: flex; gap: 6px; background: #f1f5f9; border-radius: 8px; padding: 4px; }
.schedule-header button { border: 0; background: transparent; padding: 9px 12px; border-radius: 6px; cursor: pointer; }
.schedule-header nav button.active { background: #2b3a4a; color: white; }
.back-button { border: 1px solid #cbd5e1 !important; }
.brand { color: #1e293b; }
.schedule-content { max-width: 1400px; margin: auto; padding: 24px 32px 48px; }
.input-view, .dashboard-view { display: grid; gap: 24px; }
.panel { background: white; border: 1px solid #e2e8f0; border-radius: 12px; padding: 24px; box-shadow: 0 2px 8px #64748b10; }
.panel-heading { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #f1f5f9; padding-bottom: 12px; margin-bottom: 18px; }
.panel-heading h2, .panel h2 { margin: 0; font-size: 16px; }
.panel-heading small, .panel small { color: #94a3b8; }
.project-form { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; }
.project-form label { display: grid; gap: 6px; color: #475569; font-size: 12px; font-weight: 700; }
.project-form input { border: 1px solid #cbd5e1; border-radius: 8px; padding: 9px 10px; }
.form-actions { grid-column: 1 / -1; display: flex; justify-content: flex-end; gap: 8px; border-top: 1px solid #f1f5f9; padding-top: 12px; }
.primary, .secondary, .success, .link { border: 0; border-radius: 8px; padding: 9px 16px; cursor: pointer; }
.primary { background: #4385be; color: white; }
.secondary { background: #e2e8f0; }
.success { background: #27ae60; color: white; }
.link { background: transparent; color: #4385be; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; border-bottom: 1px solid #f1f5f9; padding: 11px; }
thead tr { background: #f8fafc; }
.empty { text-align: center; color: #94a3b8; padding: 32px; }
.deadline { color: #0369a1; }
.over { color: #e11d48; font-weight: 700; }
.status { border-radius: 999px; padding: 4px 8px; font-size: 11px; font-weight: 700; }
.over-status { background: #ffe4e6; color: #be123c; }
.ok-status { background: #d1fae5; color: #047857; }
.actions button { border: 0; border-radius: 6px; background: #e2e8f0; padding: 6px 9px; margin-right: 5px; }
.actions .delete { background: #f43f5e; color: white; }
.empty-dashboard { text-align: center; padding: 48px; }
.chart-icon { width: 56px; height: 56px; margin: auto; border-radius: 50%; background: #f1f5f9; display: grid; place-items: center; }
.chart-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
canvas { width: 100% !important; height: 320px !important; margin-top: 12px; }
@media (max-width: 900px) {
  .home-page { grid-template-columns: 1fr; }
  .side-panel, .main-panel, .communication-panel { border-right: 0; border-bottom: 1px solid #e2e8f0; }
  .project-form { grid-template-columns: repeat(2, 1fr); }
  .chart-grid { grid-template-columns: 1fr; }
  .schedule-header { align-items: flex-start; flex-wrap: wrap; }
  .schedule-header nav { width: 100%; margin-left: 0; }
}
@media (max-width: 600px) {
  .project-form { grid-template-columns: 1fr; }
  .schedule-header { padding: 10px 16px; }
  .schedule-content { padding-inline: 16px; }
  .panel-heading { align-items: flex-start; gap: 10px; }
  .schedule-header nav button { flex: 1; }
}
</style>
