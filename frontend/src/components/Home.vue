
<template>
  <div class="home-container">

    <!-- 左側ナビゲーション -->
    <aside class="left-panel">

      <div class="workspace-brand">
        <span class="brand-icon">&lt;/&gt;</span>
        <strong>チーム開発ワークスペース</strong>
      </div>

      <nav class="navigation">

        <button class="nav-button active"
          @click="router.push('/')">
          <span class="nav-icon">⌂</span>
          ホーム
        </button>

        <section class="deadlines" aria-labelledby="deadline-heading">
          <h2 id="deadline-heading">期限が近いタスク</h2>
          <p v-if="taskLoading" class="muted">取得中...</p>
          <p v-else-if="taskError" class="overdue">タスクを取得できませんでした</p>
          <p v-else-if="!nearestTasks.length" class="muted">期限付きの未完了タスクはありません</p>
          <button v-for="task in nearestTasks" v-else
            :key="task.teamId + '-' + task.id"
            class="deadline-item"
            @click="openTask(task)">
            <strong :title="task.title">{{ task.title }}</strong>
            <span class="muted" :title="task.projectName">{{ task.projectName }}</span>
            <span class="deadline-date" :class="task.urgency">
              <time :datetime="task.due_date">{{ task.due_date }}</time>
              <b>{{ deadlineLabel(task.due_date) }}</b>
            </span>
          </button>
          <button class="all-tasks" @click="goToSchedule">すべてのタスクを確認する</button>
        </section>

        <div class="nav-divider"></div>

        <button class="nav-button"
          @click="showProjects = true">
          <span class="nav-icon">▱</span>
          プロジェクト一覧
        </button>

        <button class="nav-button"
          @click="goToRegistration">
          <span class="nav-icon">＋</span>
          チーム・プロジェクト追加
        </button>

        <button class="nav-button"
          @click="goToEditor">
          <span class="nav-icon">&lt;/&gt;</span>
          エディタ
        </button>

      </nav>

      <div class="bottom-buttons">
        <button class="nav-button" @click="showProfile = true">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
            <circle cx="12" cy="7" r="4"/>
            <path d="M4 21a8 8 0 0 1 16 0Z"/>
          </svg>
          プロフィール
        </button>

        <button class="nav-button"
          @click="showSettings = true">
          <span class="nav-icon">⚙</span>
          設定
        </button>

        <button class="nav-button logout-button"
          @click="handleLogout"
          :disabled="isLoggingOut">

          <span class="nav-icon">↪</span>

          {{ isLoggingOut ? '処理中...' : 'ログアウト' }}

        </button>

      </div>

    </aside>

    <!-- 中央コンテンツ -->
    <main class="center-panel">

      <!-- 自分の担当作業 -->
      <section class="panel">

        <div class="panel-header">

          <div class="my-task-actions">
            <h2>自分の担当作業</h2>
            <button class="outline-button" :disabled="taskLoading || !unfinishedTasks.length"
              @click="openAction('complete')">完了</button>
            <button class="outline-button" :disabled="taskLoading || !myTasks.length"
              @click="openAction('note')">補足</button>
          </div>

          <button class="outline-button"
            @click="loadMyTasks"
            :disabled="taskLoading">

            ↻ 最新情報を取得

          </button>

        </div>

        <p v-if="taskLoading" class="muted">
          担当作業を取得しています...
        </p>

        <p v-else-if="taskError" class="overdue">
          {{ taskError }}
        </p>

        <template v-else>

          <div class="task-summary">

            <div class="summary-card">

              <span class="summary-icon">☑</span>

              <div>
                <small>担当タスク</small>
                <strong>{{ myTasks.length }}</strong>
              </div>

            </div>

            <div class="summary-card">

              <span class="summary-icon">◔</span>

              <div>
                <small>作業中</small>
                <strong>{{ inProgressCount }}</strong>
              </div>

            </div>

            <div class="summary-card">

              <span class="summary-icon">✓</span>

              <div>
                <small>完了</small>
                <strong>{{ completedCount }}</strong>
              </div>

            </div>

          </div>

          <div class="progress-label">
            個人の進捗率：{{ myProgress }}%
          </div>

          <div class="progress-track"
            role="progressbar"
            :aria-valuenow="myProgress"
            aria-valuemin="0"
            aria-valuemax="100">

            <div class="progress-fill"
              :style="{ width: myProgress + '%' }">
            </div>

          </div>

        </template>

      </section>

      <!-- チーム全体の進捗 -->
      <section class="panel team-progress-panel">
        <div class="panel-header">
          <h2 v-if="activeProject" class="project-heading" :title="headingText">
            <span>{{ activeProject.name }}の全体進捗</span>
            <small>{{ deadlineText }}</small>
          </h2>
          <h2 v-else>チーム全体の進捗</h2>
          <button class="outline-button" @click="loadMyTasks" :disabled="taskLoading">
            ↻ 最新情報を取得
          </button>
        </div>

        <p v-if="taskLoading" class="muted">チーム進捗を取得しています...</p>
        <p v-else-if="taskError" class="overdue">{{ taskError }}</p>
        <template v-else>
          <div class="team-selectors">
            <label>
              チーム
              <select v-model="selectedTeamId" @change="onTeamScopeChange">
                <option v-for="team in availableTeams" :key="team.id" :value="String(team.id)">
                  {{ team.name }}
                </option>
              </select>
            </label>
            <label>
              プロジェクト
              <select v-model="selectedProjectId" :disabled="!selectedTeamProjects.length">
                <option value="">チーム全体</option>
                <option
                  v-for="project in selectedTeamProjects"
                  :key="project.id"
                  :value="String(project.projectId)"
                >
                  {{ project.name }}
                </option>
              </select>
            </label>
          </div>

          <div class="team-summary">
            <div><span>全タスク</span><strong>{{ teamTaskStats.total }}</strong></div>
            <div><span>未着手</span><strong class="todo-text">{{ teamTaskStats.todo }}</strong></div>
            <div><span>作業中</span><strong class="working-text">{{ teamTaskStats.inProgress }}</strong></div>
            <div><span>完了</span><strong class="done-text">{{ teamTaskStats.done }}</strong></div>
            <div><span>進捗率</span><strong class="team-progress-rate">{{ teamProgress }}%</strong></div>
          </div>

          <div class="progress-label">
            チーム全体の進捗率：{{ teamProgress }}%
          </div>
          <div class="progress-track" role="progressbar" :aria-valuenow="teamProgress" aria-valuemin="0" aria-valuemax="100">
            <div class="progress-fill" :style="{ width: teamProgress + '%' }"></div>
          </div>
        </template>
      </section>

      <!-- 担当タスク一覧 -->
      <section class="panel task-panel">

        <div class="panel-header">
          <h2>
            <span class="blue-text">▤</span>
            担当タスク一覧
          </h2>
          <small>{{ myTasks.length }}件</small>
        </div>

        <p v-if="taskLoading" class="muted">
          読み込み中...
        </p>

        <p v-else-if="taskError" class="overdue">
          タスクを取得できませんでした。
        </p>

        <p v-else-if="!myTasks.length" class="muted">
          担当タスクはありません。
        </p>

        <div v-else class="task-list">

          <div v-for="task in myTasks"
            :key="`${task.teamId}-${task.id}`"
            class="task-row">

            <span class="task-icon">▤</span>

            <div class="task-info">

              <strong>{{ task.title }}</strong>

              <small>
                {{ task.teamName }} /
                {{ task.projectName }}
              </small>

              <small :class="{
                overdue:
                  task.status !== 'DONE' &&
                  task.due_date &&
                  remainingDays(task.due_date) < 0
              }">

                {{ task.due_date
                  ? '期限：' + task.due_date
                  : '期限未設定' }}

                {{ task.status !== 'DONE' && task.due_date
                  ? deadlineLabel(task.due_date)
                  : '' }}

              </small>

            </div>

            <span class="task-status"
              :class="{
                'status-progress': task.status === 'IN_PROGRESS',
                'status-done': task.status === 'DONE'
              }">

              {{ STATUS_LABELS[task.status] || task.status }}

            </span>

          </div>

        </div>

        <button class="primary-button schedule-button"
          @click="goToSchedule">

          ▦ スケジュールを確認する ›

        </button>

      </section>

    </main>

    <!-- 右側チーム情報 -->
    <aside class="right-panel" :class="{ collapsed: communicationCollapsed }">
      <!-- メンバー欄 -->
      <section class="panel member-panel">

        <div class="panel-header">

          <h2>
            <span class="blue-text">♧</span>
            メンバー
            <small class="member-count">
              {{ members.length }}人
            </small>
          </h2>

          <button class="outline-button"
            :disabled="!selectedTeam || memberLoading || !!memberError" @click="addMember">

            ＋ メンバーを追加

          </button>

        </div>

        <div class="team-selectors">
          <label>チーム
            <select v-model="selectedTeamId" @change="onTeamScopeChange" :disabled="taskLoading">
              <option v-for="team in availableTeams" :key="team.id" :value="String(team.id)">{{ team.name }}</option>
            </select>
          </label>
          <label v-if="selectedTeam?.invite_code">招待コード
            <input readonly :value="selectedTeam.invite_code" @click="$event.target.select()" />
          </label>
        </div>
        <div class="member-list">

          <div v-for="member in members.slice(0, 4)"
            :key="member.id"
            class="member-item">

            <div class="member-avatar">
              <UserAvatar :id="member.userId">{{ (member.name || '?').charAt(0) }}</UserAvatar>
            </div>

            <div class="member-info">
              <strong>{{ member.name }}</strong>
              <small>{{ member.role }}</small>
            </div>

          </div>
          <button
            v-if="members.length > 4"
            type="button"
            class="outline-button member-more"
            @click="showMembers = true"
          >
            ほか{{ members.length - 4 }}人をすべて見る
          </button>

        </div>

        <p v-if="memberLoading" class="muted">
          メンバー情報を取得しています...
        </p>

        <p v-else-if="memberError" class="overdue">
          {{ memberError }}
        </p>

        <p v-else-if="!members.length" class="muted">
          メンバーが登録されていません。
        </p>

        <small v-if="previewMemberCount" class="preview-note">
          この画面で追加した{{ previewMemberCount }}人はプレビューのみです。実際の招待・権限付与は行われていません。
        </small>

      </section>
      <CommunicationPanel
        :author-id="currentUser?.id"
        :projects="selectedTeamProjects"
        :activities="recentActivities"
        v-model:project-id="selectedProjectId"
        v-model:collapsed="communicationCollapsed"
        :author-name="currentUser?.name || auth.currentUser?.displayName || auth.currentUser?.email || '自分'"
      />
    </aside>

    <!-- 設定画面 -->
    <ProfileModal v-if="showProfile" @close="showProfile = false" @saved="applyProfile" />

    <div v-if="showSettings"
      class="modal-overlay"
      @click.self="showSettings = false">

      <section class="settings-modal"
        role="dialog"
        aria-label="設定"
        aria-modal="true">

        <div class="panel-header">
          <h2>設定</h2>
          <button class="outline-button"
            @click="showSettings = false">
            ×
          </button>
        </div>

        <div class="setting-row">
          <span>テーマ</span>
          <strong>ライトモード</strong>
        </div>

        <div class="setting-row">
          <span>ログイン中</span>
          <small>
            {{ auth.currentUser?.email || '未取得' }}
          </small>
        </div>

        <button class="primary-button"
          @click="showSettings = false">
          閉じる
        </button>

      </section>

    </div>

    <div v-if="showMembers"
      class="modal-overlay"
      @click.self="showMembers = false">
      <section class="settings-modal member-modal" role="dialog" aria-modal="true" aria-label="メンバー一覧">
        <div class="panel-header">
          <h2>メンバー（{{ members.length }}人）</h2>
          <button class="outline-button" type="button" @click="showMembers = false">×</button>
        </div>
        <div class="member-modal-list">
          <div v-for="member in members" :key="`modal-${member.id}`" class="member-item">
            <div class="member-avatar">
              <UserAvatar :id="member.userId">{{ (member.name || '?').charAt(0) }}</UserAvatar>
            </div>
            <div class="member-info">
              <strong>{{ member.name }}</strong>
              <small>{{ member.role }}</small>
            </div>
          </div>
        </div>
      </section>
    </div>

    <dialog ref="actionDialog" class="settings-modal action-dialog" aria-labelledby="action-title"
      @cancel="saving && $event.preventDefault()">
      <form @submit.prevent="saveAction">
        <div class="panel-header">
          <h2 id="action-title">{{ completing ? '担当タスクを完了' : '担当タスクの補足' }}</h2>
          <button type="button" class="outline-button" :disabled="saving" @click="actionDialog.close()">閉じる</button>
        </div>
        <label>担当タスク
          <select v-model="actionTask" required :disabled="saving" @change="actionError = ''">
            <option disabled :value="null">タスクを選択</option>
            <option v-for="task in completing ? unfinishedTasks : myTasks"
              :key="task.teamId + '-' + task.id" :value="task">
              {{ task.teamName }} / {{ task.projectName }} / {{ task.title }}
            </option>
          </select>
        </label>
        <label v-if="!completing">補足（タスクの説明）
          <textarea v-model="note" rows="5" :disabled="saving || !actionTask"></textarea>
        </label>
        <p v-if="actionError" role="alert" class="overdue">{{ actionError }}</p>
        <button class="primary-button" :disabled="saving || !actionTask">
          {{ saving ? '保存中…' : completing ? '完了にする' : '補足を保存' }}
        </button>
      </form>
    </dialog>

    <div v-if="selectedTask" class="modal-overlay" @click.self="selectedTask = null">
      <section class="settings-modal" role="dialog" aria-label="タスク詳細">
        <div class="panel-header">
          <h2>{{ selectedTask.title }}</h2>
          <button class="outline-button" @click="selectedTask = null">閉じる</button>
        </div>
        <p>{{ selectedTask.teamName }} / {{ selectedTask.projectName }}</p>
        <p>{{ STATUS_LABELS[selectedTask.status] }}　期限：{{ selectedTask.due_date }}</p>
        <p>{{ selectedTask.description }}</p>
      </section>
    </div>

    <div v-if="showProjects" class="modal-overlay" @click.self="showProjects = false">
      <section class="settings-modal" role="dialog" aria-label="参加中のプロジェクト">
        <div class="panel-header">
          <h2>参加中のプロジェクト</h2>
          <button class="outline-button" @click="showProjects = false">閉じる</button>
        </div>
        <p v-if="taskLoading">取得中...</p>
        <p v-else-if="taskError">{{ taskError }}</p>
        <p v-else-if="!availableProjects.length">プロジェクトはありません。</p>
        <button v-for="project in availableProjects" :key="project.id" class="nav-button"
          @click="openSchedule(project.teamId, project.projectId)">
          {{ project.teamName }} / {{ project.name }}
        </button>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted } from "vue";
import { useRouter } from "vue-router";
import { signOut } from "firebase/auth";

import { auth } from "../firebase";
import CommunicationPanel from "./CommunicationPanel.vue";
import ProfileModal from "./ProfileModal.vue";
import UserAvatar from "./UserAvatar.vue";

import {
  getCurrentUser,
  getTeams,
  getProjects,
  getMembers,
  getTasks,
  updateTask,
  getFiles,
  filterMyTasks,
  calculateProgress,
  STATUS_LABELS
} from "../services/taskApi";

const router = useRouter();

const myTasks = ref([]);
const availableProjects = ref([]);
const availableTeams = ref([]);
const allTeamTasks = ref([]);
const selectedTeamId = ref("");
const selectedProjectId = ref("");
const teamMembers = ref([]);
const selectedTeam = computed(() => availableTeams.value.find(team => String(team.id) === selectedTeamId.value));
const members = computed(() => teamMembers.value.filter(member => String(member.teamId) === selectedTeamId.value));
const showProjects = ref(false);
const selectedTask = ref(null);
const failedTeams = ref([]);
const currentUser = ref(null);
const taskLoading = ref(false);
const taskError = ref("");
const memberLoading = ref(false);
const memberError = computed(() => taskError.value || (failedTeams.value.includes(selectedTeamId.value)
  ? "メンバー情報を取得できませんでした。" : ""));
const isLoggingOut = ref(false);
const showSettings = ref(false);
const showProfile = ref(false);

function applyProfile(user) {
  currentUser.value = user;
  for (const member of teamMembers.value) {
    if (member.userId === user.id) member.name = user.name;
  }
}
const showMembers = ref(false);
const communicationCollapsed = ref(false);
const previewMemberCount = computed(() =>
  members.value.filter(member => member.isPreview).length
);

const recentFiles = ref([]);

// 進捗情報
const myProgress = computed(() =>
  calculateProgress(myTasks.value)
);

const inProgressCount = computed(() =>
  myTasks.value.filter(
    task => task.status === "IN_PROGRESS"
  ).length
);

const completedCount = computed(() =>
  myTasks.value.filter(
    task => task.status === "DONE"
  ).length
);

const selectedTeamProjects = computed(() =>
  availableProjects.value.filter(
    project => String(project.teamId) === selectedTeamId.value
  )
);

const teamScopedTasks = computed(() => {
  const teamTasks = allTeamTasks.value.filter(
    task => String(task.teamId) === selectedTeamId.value
  );
  if (!selectedProjectId.value) return teamTasks;
  return teamTasks.filter(
    task => String(task.project_id) === selectedProjectId.value
  );
});

const activeProject = computed(() => selectedTeamProjects.value.find(
  project => String(project.projectId) === selectedProjectId.value
));

const deadlineText = computed(() => {
  const due = teamScopedTasks.value.reduce((last, task) =>
    task.due_date && task.due_date > last ? task.due_date : last, "");
  if (!due) return "タスク最終期限：未設定";
  const [, month, day] = due.split("-").map(Number);
  return "タスク最終期限：" + month + "月" + day + "日　" + deadlineLabel(due);
});
const headingText = computed(() => activeProject.value?.name + "の全体進捗　" + deadlineText.value);

const teamTaskStats = computed(() => ({
  total: teamScopedTasks.value.length,
  todo: teamScopedTasks.value.filter(task => task.status === "TODO").length,
  inProgress: teamScopedTasks.value.filter(task => task.status === "IN_PROGRESS").length,
  done: teamScopedTasks.value.filter(task => task.status === "DONE").length
}));

const teamProgress = computed(() =>
  teamTaskStats.value.total
    ? Math.round(teamTaskStats.value.done / teamTaskStats.value.total * 100)
    : 0
);

// 最も期限が近いタスク
const nearestTasks = computed(() =>
  myTasks.value
    .filter(task =>
      task.status !== "DONE" && task.due_date
    )
    .sort((a, b) =>
      a.due_date.localeCompare(b.due_date)
    )
    .slice(0, 3)
    .map(task => {
      const days = remainingDays(task.due_date);
      return { ...task, urgency: days < 0 ? "overdue" : days <= 3 ? "due-soon" : "" };
    })
);

// 残り日数
function remainingDays(value) {

  const now = new Date();
  const [y, m, d] = value.split("-").map(Number);

  return Math.round(
    (
      Date.UTC(y, m - 1, d) -
      Date.UTC(
        now.getFullYear(),
        now.getMonth(),
        now.getDate()
      )
    ) / 86400000
  );
}

function deadlineLabel(value) {

  const days = remainingDays(value);

  if (days < 0) return `${-days}日超過`;
  if (days === 0) return "本日期限";

  return `残り${days}日`;
}

// 既存APIからタスク情報を取得
async function loadMyTasks() {

  if (taskLoading.value) return;

  taskLoading.value = true;
  taskError.value = "";
  memberLoading.value = true;
  failedTeams.value = [];
  teamMembers.value = [];
  recentFiles.value = [];

  try {

    const user = await getCurrentUser();
    currentUser.value = user;
    const teams = await getTeams();
    availableTeams.value = teams;

    const groups = await Promise.all(
      teams.map(async team => {

        const [projects, tasks] = await Promise.all([
          getProjects(team.id),
          getTasks(team.id)
        ]);

        return {
          teamId: team.id,
          teamName: team.name,
          projects: projects.map(project => ({
            ...project,
            id: `${team.id}-${project.id}`,
            projectId: project.id,
            teamId: team.id,
            name: project.name,
            teamName: team.name
          })),
          allTasks: tasks.map(task => ({
            ...task,
            teamId: team.id,
            teamName: team.name,
            projectName: projects.find(
              project => String(project.id) === String(task.project_id)
            )?.name || "プロジェクト未設定"
          })),
          tasks: filterMyTasks(tasks, user.id)
            .map(task => ({
              ...task,
              teamId: team.id,
              teamName: team.name,
              projectName: projects.find(
                project =>
                  String(project.id) ===
                  String(task.project_id)
              )?.name || "プロジェクト未設定"
            }))
        };

      })
    );

    availableProjects.value =
      groups.flatMap(group => group.projects);

    allTeamTasks.value =
      groups.flatMap(group => group.allTasks);

    if (!availableTeams.value.some(team => String(team.id) === selectedTeamId.value)) {
      selectedTeamId.value =
        availableTeams.value.length ? String(availableTeams.value[0].id) : "";
      selectedProjectId.value = "";
    }

    if (!selectedTeamProjects.value.some(project => String(project.projectId) === selectedProjectId.value)) {
      selectedProjectId.value = "";
    }
    myTasks.value = groups
      .flatMap(group => group.tasks)
      .sort((a, b) =>
        Number(a.status === "DONE") -
        Number(b.status === "DONE") ||
        (a.due_date || "9999-12-31")
          .localeCompare(b.due_date || "9999-12-31")
      );

    const memberResults = await Promise.allSettled(
      groups.map(group => getMembers(group.teamId))
    );
    teamMembers.value = memberResults.flatMap((result, index) => {
      if (result.status === "rejected") return [];

      const team = groups[index];
      return result.value.map(member => ({
        id: `${team.teamId}-${member.user_id}`,
        userId: member.user_id,
        teamId: team.teamId,
        teamName: team.teamName,
        name: (member.user_id === currentUser.value?.id && currentUser.value.name) || member.name || member.email,
        role: member.role
      }));
    });

    failedTeams.value = groups
      .filter((_, index) => memberResults[index].status === "rejected")
      .map(group => String(group.teamId));
    await loadRecentFiles();

  } catch (error) {

    myTasks.value = [];
    availableProjects.value = [];
    availableTeams.value = [];
    allTeamTasks.value = [];
    selectedTeamId.value = "";
    selectedProjectId.value = "";
    teamMembers.value = [];

    taskError.value =
      error.message || "担当作業の取得に失敗しました。";

  } finally {

    taskLoading.value = false;
    memberLoading.value = false;

  }

}

function onTeamScopeChange() {
  selectedProjectId.value = "";
}

onMounted(loadMyTasks);

async function loadRecentFiles() {
  const uid = auth.currentUser?.uid;
  if (!uid) return;
  try {
    const history = JSON.parse(localStorage.getItem("recent-file-history:" + uid) || "[]");
    if (!Array.isArray(history) || !history.some(file => file?.teamId && file.projectId)) return;
    const files = await getFiles();
    recentFiles.value = files.flatMap(file => {
      const entry = history.find(item => item?.userId === uid && String(item.id) === String(file.id));
      return entry?.teamId && entry.projectId ? [{ ...entry, name: file.name, updatedAt: file.updated_at }] : [];
    });
  } catch {
    recentFiles.value = [];
  }
}

const recentActivities = computed(() => {
  if (taskLoading.value || taskError.value) return [];
  const projects = selectedTeamProjects.value.filter(project =>
    !selectedProjectId.value || String(project.projectId) === selectedProjectId.value
  );
  const ids = new Set(projects.map(project => String(project.projectId)));
  const names = new Map(members.value.filter(m => !m.isPreview).map(m => [m.userId, m.name]));
  const actor = id => names.get(id) || "ユーザー #" + id;
  return [
    ...projects.map(project => ({
      id: project.id, type: "project", action: "プロジェクトを作成",
      target: project.name, userName: actor(project.created_by), updatedAt: project.created_at
    })),
    ...teamScopedTasks.value.filter(task => (!task.project_id && !selectedProjectId.value) || ids.has(String(task.project_id))).map(task => ({
      id: "task-" + task.id, type: "task", action: "タスクを作成",
      target: task.title, userName: actor(task.user_id), updatedAt: task.created_at
    })),
    ...recentFiles.value.filter(file => String(file.teamId) === selectedTeamId.value &&
      ids.has(String(file.projectId))).map(file => ({
      id: "file-" + file.id, type: "file", action: "ファイルを更新",
      target: file.name, userName: currentUser.value?.name || "自分", updatedAt: file.updatedAt
    }))
  ].filter(item => Number.isFinite(Date.parse(item.updatedAt)))
    .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
});

// メンバー追加（画面内のみ）
function addMember() {

  const name = window.prompt(
    "画面内のプレビューに追加するメンバーの名前を入力してください（実際のチーム招待・権限付与は行われません）"
  );

  if (!name || !name.trim()) return;

  const trimmedName = name.trim();

  if (members.value.some(
    member => member.name === trimmedName
  )) {

    window.alert("このメンバーはすでに登録されています。");
    return;

  }

  teamMembers.value.push({
    teamId: selectedTeamId.value,
    id: `preview-${Date.now()}`,
    name: trimmedName,
    role: "プレビュー",
    isPreview: true
  });

}

// ページ移動
function goToSchedule() {
  openSchedule(selectedTeamId.value, selectedProjectId.value);
}

function openSchedule(teamId, projectId, taskId) {
  router.push({ name: "schedule", query: {
    teamId, projectId: projectId || undefined, taskId, today: "1"
  } });
}

function goToEditor() {
  router.push("/Editor");
}

const unfinishedTasks = computed(() => myTasks.value.filter(task => task.status !== "DONE"));
const actionDialog = ref(null);
const actionTask = ref(null);
const completing = ref(false);
const saving = ref(false);
const note = ref("");
const actionError = ref("");

watch(actionTask, task => { note.value = task?.description ?? ""; });

function openAction(mode) {
  completing.value = mode === "complete";
  actionTask.value = null;
  actionError.value = "";
  actionDialog.value.showModal();
}

async function saveAction() {
  const task = actionTask.value;
  if (!task || saving.value) return;
  saving.value = true;
  actionError.value = "";
  try {
    await updateTask(task.teamId, task.id, {
      title: task.title,
      description: completing.value ? task.description : note.value || null,
      status: completing.value ? "DONE" : task.status,
      assignee_id: task.assignee_id
    });
    actionDialog.value.close();
    await loadMyTasks();
  } catch (error) {
    actionError.value = error.message || "保存できませんでした。";
  } finally {
    saving.value = false;
  }
}

function openTask(task) {
  if (task.project_id) openSchedule(task.teamId, task.project_id, task.id);
  else selectedTask.value = task;
}

function goToRegistration() {
  router.push({
    name: "ProjectRegister",
    query: { mode: "add" }
  });
}

// ログアウト
async function handleLogout() {

  if (isLoggingOut.value) return;

  if (!window.confirm("ログアウトしますか？")) {
    return;
  }

  isLoggingOut.value = true;

  try {

    await signOut(auth);
    await router.replace("/login");

  } catch {

    window.alert(
      "ログアウトに失敗しました。もう一度お試しください。"
    );

  } finally {

    isLoggingOut.value = false;

  }

}
</script>

<style scoped>
* {
  box-sizing: border-box;
}

.home-container {
  --background: #F5F7FA;
  --panel: #FFFFFF;
  --surface: #F8FAFC;
  --border: #E2E8F0;
  --text: #172033;
  --muted: #64748B;
  --blue: #087BFF;
  --error: #DC2626;

  display: grid;
  grid-template-columns:
    clamp(200px, 18vw, 260px)
    minmax(0, 1fr)
    clamp(300px, 30vw, 440px);

  width: 100%;
  height: 100vh;
  height: 100dvh;

  background: var(--background);
  color: var(--text);
  color-scheme: light;

  font-family: "Noto Sans JP", "Yu Gothic", sans-serif;
  font-size: 14px;
  text-align: left;
  overflow: hidden;
}

button {
  font-family: inherit;
  font-size: 13px;
  cursor: pointer;
  transition: background 0.15s;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

button:focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 2px;
}

h2 {
  margin: 0;
  font-size: 17px;
  color: var(--text);
}

small {
  color: var(--muted);
}

.muted {
  color: var(--muted);
}

.blue-text {
  color: #79b8ff;
  margin-right: 5px;
}

.overdue {
  color: var(--error) !important;
  font-weight: bold;
}

/* 左側メニュー */
.left-panel {
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 16px 12px;
  background: #FFFFFF;
  border-right: 1px solid var(--border);
  overflow-y: auto;
}

.workspace-brand {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 5px 0 20px;
  border-bottom: 1px solid var(--border);
  font-size: 12px;
}

.brand-icon {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  flex-shrink: 0;
  border-radius: 6px;
  background: #E3EFFF;
  color: #087BFF;
  font-size: 15px;
  font-weight: bold;
}

.navigation {
  overflow-y: auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 14px;
}

.navigation > * { flex-shrink: 0; }

.nav-button {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: 43px;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--text);
  text-align: left;
}

.nav-button:hover {
  background: #F1F5F9;
}

.nav-button.active {
  background: #E3EFFF;
  border-color: transparent;
  color: #087BFF;
}

.nav-icon {
  width: 22px;
  flex-shrink: 0;
  font-size: 19px;
  text-align: center;
}

.nav-divider {
  height: 1px;
  margin: 10px 0;
  background: var(--border);
}

.deadlines {
  margin: 4px 0;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  line-height: 1.4;
}

.deadlines h2, .deadlines p {
  padding: 9px;
  font-size: 13px;
}

.deadlines button {
  display: grid;
  width: 100%;
  grid-template-columns: minmax(0, 1fr);
  gap: 2px;
  padding: 7px 9px;
  background: transparent;
  border: none;
  border-top: 1px solid var(--border);
  color: inherit;
  font-size: 12px;
  line-height: 1.4;
  text-align: left;
}

.deadlines button:hover { background: #E3EFFF; }
.deadlines button.all-tasks { color: var(--blue); text-align: center; }
.deadline-item strong, .deadline-item .muted {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.deadline-date {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  font-size: 11px;
}
.due-soon { color: #C25908; }

.bottom-buttons {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: auto;
  padding-top: 20px;
}

.logout-button:hover {
  background: #382023;
  color: #f87171;
}

/* 中央コンテンツ */
.center-panel {
  min-width: 0;
  min-height: 0;
  display: grid;
  grid-template-rows:
    minmax(0, min(215px, 26dvh))
    minmax(0, min(305px, 36dvh))
    minmax(0, 1fr);
  gap: 10px;
  padding: 10px;
  overflow: hidden;
}

.right-panel {
  display: grid;
  grid-template-rows: minmax(0, 2fr) minmax(0, 3fr);
  gap: 10px;
  min-width: 0;
  min-height: 0;
  padding: 10px;
  overflow: hidden;
  background: var(--background);
}

.right-panel.collapsed {
  grid-template-rows: minmax(0, 1fr) 54px;
}

.panel {
  min-height: 0;
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
}

.task-panel,
.member-panel,
.team-progress-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  flex-shrink: 0;
  margin-bottom: 8px;
}

.outline-button {
  padding: 7px 11px;
  border: 1px solid #CBD5E1;
  border-radius: 5px;
  background: transparent;
  color: var(--text);
}

.outline-button:hover {
  background: #F1F5F9;
}

.primary-button {
  width: 100%;
  padding: 11px 14px;
  border: 1px solid #087BFF;
  border-radius: 6px;
  background: #087BFF;
  color: #ffffff;
  font-weight: bold;
}

.primary-button:hover {
  background: #0068DD;
}

/* 担当作業 */
.task-summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.summary-card {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 8px 10px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
}

.summary-icon {
  color: #60a5fa;
  font-size: 25px;
}

.summary-card small {
  display: block;
  font-size: 12px;
}

.summary-card strong {
  display: block;
  margin-top: 4px;
  font-size: 24px;
  line-height: 1.2;
}

.progress-label {
  margin: 8px 0 6px;
  font-weight: bold;
}

.progress-track {
  height: 10px;
  border-radius: 6px;
  background: #E2E8F0;
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: 6px;
  background: #2f81f7;
  transition: width 0.3s;
}

/* タスク一覧 */
.task-panel .panel-header {
  padding-bottom: 14px;
  margin-bottom: 0;
  border-bottom: 1px solid var(--border);
}

.task-list {
  min-height: 0;
  overflow-y: auto;
}

.task-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 7px 4px;
  border-bottom: 1px solid var(--border);
}

.task-icon {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 5px;
  background: #E3EFFF;
  color: #087BFF;
}

.task-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
  overflow-wrap: anywhere;
}

.task-info small {
  font-size: 11px;
}

.task-status {
  flex-shrink: 0;
  padding: 5px 10px;
  border-radius: 5px;
  background: #F1F5F9;
  color: #64748B;
  font-size: 11px;
  font-weight: bold;
}

.status-progress {
  background: #DBEAFE;
  color: #2563EB;
}

.status-done {
  background: #DCFCE7;
  color: #16A34A;
}

.schedule-button {
  min-height: 36px;
  margin-top: 6px;
  margin-top: auto;
}

/* メンバー欄 */
.member-count {
  margin-left: 8px;
  font-size: 11px;
  font-weight: normal;
}

.member-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(190px, 100%), 1fr));
  gap: 10px;
}

.member-more {
  width: fit-content;
  min-height: 30px;
  margin-top: 6px;
  align-self: flex-start;
}

.member-modal {
  max-height: 70vh;
  overflow: hidden;
}

.member-modal-list {
  max-height: calc(70vh - 70px);
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  overflow-y: auto;
}

.member-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 7px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
}

.member-avatar {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  border-radius: 50%;
  background: #E3EFFF;
  color: #087BFF;
  font-weight: bold;
}

.member-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.member-info strong {
  font-size: 13px;
}

.member-info small {
  font-size: 11px;
}

.preview-note {
  display: block;
  margin-top: 12px;
  font-size: 10px;
}

.team-selectors {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.team-selectors label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
}

.team-selectors select {
  height: 38px;
  padding: 0 9px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: #FFFFFF;
  color: var(--text);
}

.team-summary {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

.team-summary div {
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
}

.team-summary span,
.team-summary strong {
  display: block;
}

.team-summary span {
  color: var(--muted);
  font-size: 11px;
}

.team-summary strong {
  margin-top: 4px;
  font-size: 20px;
}

.todo-text { color: #64748B; }
.working-text { color: #2563EB; }
.done-text { color: #16A34A; }
.team-progress-rate { color: #087BFF; }

.activity-list,
.recent-file-list {
  display: flex;
  flex-direction: column;
}

.activity-row {
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr);
  gap: 8px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}

.activity-row:last-child {
  border-bottom: 0;
}

.activity-icon,
.file-icon {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 6px;
  background: #E3EFFF;
  color: #087BFF;
  font-size: 11px;
  font-weight: 700;
}

.activity-row div {
  min-width: 0;
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: baseline;
  gap: 6px;
  overflow-wrap: anywhere;
}

.activity-row time {
  color: var(--muted);
  font-size: 10px;
}

.activity-row small {
  grid-column: 2;
}

.integration-note {
  display: block;
  margin-top: 10px;
  font-size: 10px;
}

.recent-file-row {
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 10px 4px;
  border: 0;
  border-bottom: 1px solid var(--border);
  background: transparent;
  color: var(--text);
  text-align: left;
}

.recent-file-row:last-child {
  border-bottom: 0;
}

.recent-file-row:hover {
  background: #F8FAFC;
}

.recent-file-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  overflow-wrap: anywhere;
}

.recent-file-row time {
  color: var(--muted);
  font-size: 10px;
}

/* 設定モーダル */
.modal-overlay {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(0, 0, 0, 0.65);
}

.settings-modal {
  width: min(420px, 100%);
  padding: 24px;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 8px;
}

.setting-row {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 0;
  border-bottom: 1px solid var(--border);
  overflow-wrap: anywhere;
}

.settings-modal .primary-button {
  margin-top: 20px;
}

/* スクロールバー */
.left-panel,
.center-panel {
  scrollbar-width: thin;
  scrollbar-color: #CBD5E1 transparent;
}

/* 画面幅への対応 */
@media (max-width: 1200px) {
  .home-container {
    grid-template-columns: 210px minmax(0, 1fr) minmax(270px, 30%);
  }

  .center-panel {
    padding: 12px;
  }

  .panel {
    padding: 14px;
  }

  .summary-card {
    gap: 8px;
    padding: 10px;
  }

  .summary-icon {
    font-size: 20px;
  }

}

@media (max-width: 1000px) {
  .home-container {
    grid-template-columns: 190px minmax(0, 1fr);
    height: auto;
    min-height: 100dvh;
    overflow: visible;
  }

  .left-panel {
    grid-row: span 2;
    grid-column: 1;
  }

  .center-panel {
    grid-template-rows: none;
    height: auto;
    overflow: visible;
  }

  .right-panel {
    grid-column: 2;
    min-height: 480px;
    height: auto;
  }

  .communication-panel {
    min-height: 420px;
  }

  .communication-panel.collapsed {
    min-height: 54px;
    height: 54px;
  }

  .right-panel {
    grid-column: auto;
  }

  .team-summary,
  .member-modal-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .communication-panel.collapsed .communication-header {
    flex-direction: row;
  }
}

@media (max-width: 600px) {
  .home-container {
    display: flex;
    flex-direction: column;
  }

  .left-panel {
    border-right: none;
    border-bottom: 1px solid var(--border);
    overflow: visible;
  }

  .member-list {
    grid-template-columns: 1fr;
  }

  .summary-card {
    padding: 10px;
  }

  .communication-panel {
    width: 100%;
  }

  .communication-panel.collapsed {
    min-height: 54px;
    height: 54px;
  }
}
.member-panel, .center-panel > .panel:not(.task-panel), .settings-modal {
  overflow-y: auto;
}
.settings-modal { max-height: 85dvh; }
.member-panel > *, .team-progress-panel > *, .left-panel > :not(.navigation) { flex-shrink: 0; }
@media (min-width: 1001px) and (max-height: 620px) {
  .home-container { min-height: 620px; }
  .left-panel { max-height: 100dvh; }
  .center-panel { grid-template-rows: 155px 215px minmax(0, 1fr); }
}
@media (max-width: 1000px) {
  .task-list { max-height: 420px; }
  .team-summary { grid-template-columns: repeat(auto-fit, minmax(68px, 1fr)); }
}
.member-panel .team-selectors input {
  min-width: 0;
  width: 100%;
  padding: 5px;
  border: 1px solid var(--border);
  border-radius: 5px;
  font: inherit;
}
.member-panel .panel-header { flex-wrap: wrap; }
@media (max-width: 1000px) {
  .right-panel { height: 740px; grid-template-rows: 280px minmax(0, 1fr); }
}
@media (max-width: 600px) {
  .right-panel { flex: none; }
  .member-modal-list { grid-template-columns: 1fr; }
}
.my-task-actions, .project-heading {
  display: flex;
  align-items: center;
  gap: 10px;
}
.my-task-actions { flex-wrap: wrap; }
.project-heading {
  flex: 1 1 0;
  min-width: 0;
  white-space: nowrap;
}
.project-heading > * {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.project-heading small {
  flex-shrink: 0;
  max-width: 65%;
  font-size: 12px;
  font-weight: normal;
  color: var(--muted);
}
.action-dialog { color: var(--text); }
.action-dialog::backdrop { background: rgba(0, 0, 0, 0.65); }
.action-dialog label { display: block; margin-top: 12px; }
.action-dialog select, .action-dialog textarea {
  display: block;
  width: 100%;
  margin-top: 6px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  font: inherit;
  color: inherit;
  background: var(--panel);
}
</style>
