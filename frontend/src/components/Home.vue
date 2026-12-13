<template>
  <div class="home-container">
    <EditorPasswordDialog ref="passwordSetup" />
    <TeamLeaveDialog v-if="leaveTarget" :team-id="leaveTarget.id" :request="leaveTarget.request"
      @close="leaveTarget = null" @left="afterLeave" />

    <!-- 左側メニュー -->
    <aside class="left-panel">

      <div class="top-buttons">
        <button class="date-button">{{ todayDate }}</button>
        <button class="other-button">
          その他
        </button>
      </div>

      <!-- 期限が最も近いもの -->
      <button class="deadline-button" @click="goToSchedule">
        <span class="card-title">期限が最も近いもの</span>
        <span v-if="taskLoading">取得中...</span>
        <span v-else-if="taskError">取得できませんでした</span>
        <template v-else-if="nearestTask">
          <span>{{ nearestTask.due_date }} 期限</span>
          <span>プロジェクト：{{ nearestTask.projectName }}</span>
          <strong>{{ nearestTask.title }}</strong>
          <span :class="{ overdue: remainingDays(nearestTask.due_date) < 0 }">
            {{ deadlineLabel(nearestTask.due_date) }}
          </span>
        </template>
        <span v-else>期限付きの未完了タスクはありません</span>
      </button>

      <!-- 期限が近いプロジェクト -->
      <button
        class="progress-button"
        @click="goToSchedule"
      >
        <span>期限が近いプロジェクト</span>
        <span class="small-text">プロジェクトの進捗を確認</span>
      </button>

      <!-- プロジェクト一覧 -->
      <button
        class="project-list-button"
        @click="goToCodeSharing"
      >
        <span>プロジェクト一覧</span>
        <span class="small-text">参加中のプロジェクトを確認</span>
      </button>

      <button class="project-list-button" @click="goToRegistration">
        <span>チーム・プロジェクト追加</span>
        <span class="small-text">新規作成・既存チームへの参加</span>
      </button>

      <!-- エディタ -->
      <label v-if="editorChoices.length > 1">
        編集する担当タスク
        <select v-model="editorChoice" :disabled="editorBusy">
          <option value="">選択してください</option>
          <option v-for="task in editorChoices" :key="task.id" :value="task.id">
            {{ task.teamName }} / {{ task.projectName }} / {{ task.title }}
          </option>
        </select>
      </label>
      <button
        class="editor-button"
        :disabled="editorBusy || taskLoading"
        @click="goToEditor"
      >
        <span>エディタへ</span>
        <span class="small-text">{{ editorTarget?.title || "コードの作成・編集" }}</span>
      </button>

      <!-- 左下の設定・ログアウトボタン -->
      <p v-if="editorNotice" role="status">{{ editorNotice }}</p>
      <div class="bottom-buttons">
        <button class="setting-button" @click="manageEditorPassword">
          Editorパスワード設定
        </button>

        <button
          class="logout-button"
          @click="handleLogout"
          :disabled="isLoggingOut"
        >
          {{ isLoggingOut ? '処理中...' : 'ログアウト' }}
        </button>
      </div>

    </aside>


    <!-- 中央部分 -->
    <main class="center-panel">

      <div class="center-content">

        <!-- ホームタイトル -->
        <header class="home-header">
          <div>
            <h1>ホーム</h1>
            <p>チーム開発ワークスペース</p>
          </div>

          <div class="header-actions">
            <span class="welcome-label">
              WORKSPACE
            </span>
          </div>
        </header>


        <!-- 最近編集したプロジェクト -->
        <section class="recent-project">

          <div class="project-header">
            <div>
              <span class="section-label">
                RECENT PROJECT
              </span>

              <h2>{{ projectName }}</h2>
            </div>

            <span class="status-badge">
              ● 編集中
            </span>
          </div>

          <div class="project-description">
            最後に編集したプロジェクト
          </div>

          <div class="project-meta">
            <span>最終編集</span>
            <strong>{{ lastEdited }}</strong>
          </div>

          <div class="project-divider"></div>


          <!-- メンバー一覧 -->
          <div class="member-section">

            <div class="member-header">
              <div>
                <h3>プロジェクトメンバー</h3>
                <p>このプロジェクトに参加しているメンバー</p>
              </div>

              <label class="team-selector">
                <span>TEAM</span>
                <select
                  :value="selectedTeamId || ''"
                  :disabled="isLoadingMembers || !teamOptions.length"
                  @change="loadTeamMembers(Number($event.target.value))"
                >
                  <option v-if="!teamOptions.length" value="">所属チームがありません</option>
                  <option v-for="team in teamOptions" :key="team.id" :value="team.id">
                    {{ team.name }}
                  </option>
                </select>
              </label>

              <span class="member-count">
                {{ isLoadingMembers ? "..." : `${members.length} 人` }}
              </span>
            </div>

            <p v-if="isLoadingMembers" class="member-message">
              メンバー情報を読み込んでいます...
            </p>

            <p v-else-if="memberError" class="member-message member-error" role="alert">
              {{ memberError }}
            </p>

            <button v-if="memberError" type="button" @click="loadTeamMembers()" :disabled="isLoadingMembers">&#20877;&#35501;&#12415;&#36796;&#12415;</button>

            <!-- メンバー表示 -->
            <div class="member-list">

              <template v-if="!isLoadingMembers && !memberError">
                <div
                  v-for="member in members"
                  :key="member.user_id"
                  class="member-item"
                >

                  <div
                    class="member-avatar"
                    :style="{ backgroundColor: member.color }"
                  >
                    {{ member.name.charAt(0) }}
                  </div>

                  <div class="member-info">
                    <strong>{{ member.name }}</strong>
                    <span>{{ member.role }}</span>
                  </div>

                </div>

                <div
                  v-if="members.length === 0"
                  class="empty-members"
                >
                  {{ selectedTeamId ? 'まだメンバーが登録されていません。' : '所属しているチームがありません。' }}
                </div>
              </template>

            </div>

            <div
              v-if="teamListStatus === 'success' && selectedTeam"
              class="invite-code-card"
            >
              <div class="invite-code-heading">
                <strong>{{ selectedTeam.name }} の招待コード</strong>
                <p>このコードを共有すると、他のユーザーがチームに参加できます。</p>
              </div>

              <div
                v-if="typeof selectedTeam.invite_code === 'string' && selectedTeam.invite_code.trim()"
                class="invite-code-row"
              >
                <code>{{ selectedTeam.invite_code }}</code>
                <button
                  type="button"
                  class="invite-copy-button"
                  :disabled="isCopyingInviteCode"
                  @click="copySelectedInviteCode"
                >
                  {{ isCopyingInviteCode ? 'コピー中...' : 'コピー' }}
                </button>
              </div>
              <p v-else class="invite-code-error" role="alert">
                招待コードを取得できませんでした。チーム情報を再読み込みしてください。
              </p>

              <p
                v-if="inviteCodeNotice"
                class="invite-code-notice"
                :class="{ 'invite-code-error': inviteCodeNoticeIsError }"
                :role="inviteCodeNoticeIsError ? 'alert' : 'status'"
              >
                {{ inviteCodeNotice }}
              </p>
            </div>

            <button
              v-if="teamListStatus === 'success' && teamOptions.length === 0"
              class="add-member-button"
              type="button"
              :disabled="isJoiningTeam"
              @click="goToRegistration"
            >
              <span class="plus-icon">＋</span>
              チームを作成
            </button>

            <!-- メンバー追加 -->
            <button
              class="add-member-button"
              @click="joinTeam"
              :disabled="isLoadingMembers || isJoiningTeam"
            >
              <span class="plus-icon">＋</span>
              {{ isJoiningTeam ? '参加処理中...' : '招待コードでチームに参加' }}
            </button>
            <button v-if="selectedTeam && teamListStatus === 'success'" class="leave-team-button"
              type="button" :disabled="isLoadingMembers || isJoiningTeam || editorBusy || taskLoading"
              @click="openLeaveDialog">チームから脱退する</button>
            <p v-if="memberNotice" class="member-message">
              {{ memberNotice }}
            </p>

          </div>

        </section>


        <!-- API連携：自分の担当作業 -->
        <section class="my-task-panel">
          <div class="my-task-header">
            <h3>自分の担当作業</h3>
            <button @click="loadMyTasks" :disabled="taskLoading">↻ 最新情報を取得</button>
          </div>
          <p v-if="taskLoading">担当作業を取得しています...</p>
          <p v-else-if="taskError" class="overdue">{{ taskError }}</p>
          <template v-else>
            <div class="my-task-summary">
              <div>担当タスク<strong>{{ myTasks.length }}</strong></div>
              <div>作業中<strong>{{ myTasks.filter(t => t.status === 'IN_PROGRESS').length }}</strong></div>
              <div>完了<strong>{{ myTasks.filter(t => t.status === 'DONE').length }}</strong></div>
            </div>
            <p>個人の進捗率：{{ myProgress }}%</p>
            <div class="my-progress-track"><div :style="{ width: myProgress + '%' }"></div></div>
            <p v-if="!myTasks.length">担当タスクはありません。</p>
            <div v-for="task in myTasks" :key="`${task.teamId}-${task.id}`" class="my-task-row">
              <div>
                <strong>{{ task.title }}</strong>
                <small>{{ task.teamName }} / {{ task.projectName }}</small>
                <small :class="{ overdue: task.status !== 'DONE' && task.due_date && remainingDays(task.due_date) < 0 }">
                  {{ task.due_date ? '期限：' + task.due_date : '期限未設定' }}
                  {{ task.status !== 'DONE' && task.due_date ? deadlineLabel(task.due_date) : '' }}
                </small>
              </div>
              <span :style="{ color: STATUS_COLORS[task.status] || '#64748b' }">{{ STATUS_LABELS[task.status] || task.status }}</span>
            </div>
          </template>
          <button class="my-schedule-button" @click="goToSchedule">スケジュールを確認する ›</button>
        </section>

        <!-- クイックアクセス -->
        <section class="quick-access">

          <h3>クイックアクセス</h3>

          <div class="quick-grid">

            <button
              class="quick-card"
              @click="goToEditor"
              :disabled="editorBusy || taskLoading"
            >
              <span class="quick-icon">⌨</span>
              <strong>コード編集</strong>
              <small>エディタを開く</small>
            </button>

            <button
              class="quick-card"
              @click="goToSchedule"
            >
              <span class="quick-icon">☑</span>
              <strong>タスク管理</strong>
              <small>作業状況を確認</small>
            </button>

            <button
              class="quick-card"
              @click="goToCodeSharing"
            >
              <span class="quick-icon">▤</span>
              <strong>プロジェクト</strong>
              <small>一覧を確認</small>
            </button>

            <button class="quick-card">
              <span class="quick-icon">♧</span>
              <strong>メンバー</strong>
              <small>参加者を確認</small>
            </button>

          </div>

        </section>

      </div>

    </main>


    <!-- 右側のコミュニケーション欄 -->
    <ProjectChat
      :team-id="selectedTeamId"
      :project-id="selectedProjectId"
      :projects="projects"
      :members="members"
      :current-user-id="currentUserId"
      @project-change="selectProject"
    />

  </div>
</template>


<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from "vue";
import { useRouter } from "vue-router";
import { getCurrentUser, getTeams, getProjects, getTasks, filterMyTasks, calculateProgress, STATUS_LABELS, STATUS_COLORS } from "../services/taskApi";
import { createBrowserWorkflow } from "../code-sharing/browserWorkflow";
import { homeEditorChoices, prepareHomeEditor } from "../services/editorNavigation.mjs";
import { logoutCurrentUser } from "../services/logout";

import { auth } from "../firebase";
import { apiRequest } from "../services/api";
import { clearProjectStatusCache, registrationStorageKey } from "../services/projectSetup";
import ProjectChat from "./ProjectChat.vue";
import EditorPasswordDialog from "./EditorPasswordDialog.vue";
import TeamLeaveDialog from "./TeamLeaveDialog.vue";

const router = useRouter();
const passwordSetup = ref(null);

async function manageEditorPassword() {
  try { await passwordSetup.value.ensure(auth.currentUser, 'manage'); }
  catch { editorNotice.value = "Editor専用パスワードの設定状態を確認できません。"; }
}

const myTasks = ref([]);
const taskLoading = ref(false);
const taskError = ref("");
const myProgress = computed(() => calculateProgress(myTasks.value));
const nearestTask = computed(() => myTasks.value
  .filter(t => t.status !== "DONE" && t.due_date)
  .sort((a, b) => a.due_date.localeCompare(b.due_date))[0] || null);

function remainingDays(value) {
  const now = new Date();
  const [y, m, d] = value.split("-").map(Number);
  return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())) / 86400000);
}
function deadlineLabel(value) {
  const days = remainingDays(value);
  return days < 0 ? `${-days}日超過` : days === 0 ? "本日期限" : `残り${days}日`;
}
async function loadMyTasks() {
  if (taskLoading.value) return;
  taskLoading.value = true;
  taskError.value = "";
  try {
    const user = await getCurrentUser();
    const teams = await getTeams();
    const groups = await Promise.all(teams.map(async team => {
      const [projects, tasks] = await Promise.all([getProjects(team.id), getTasks(team.id)]);
      return filterMyTasks(tasks, user.id).map(task => ({
        ...task,
        teamId: team.id,
        teamName: team.name,
        projectName: projects.find(p => String(p.id) === String(task.project_id))?.name || "プロジェクト未設定"
      }));
    }));
    myTasks.value = groups.flat().sort((a, b) =>
      Number(a.status === "DONE") - Number(b.status === "DONE") ||
      (a.due_date || "9999-12-31").localeCompare(b.due_date || "9999-12-31"));
  } catch (error) {
    myTasks.value = [];
    taskError.value = error.message || "担当作業の取得に失敗しました。";
  } finally {
    taskLoading.value = false;
  }
}
onMounted(loadMyTasks);
const today = new Date();
const dateParts = new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Tokyo', month: 'numeric', day: 'numeric', weekday: 'long' }).formatToParts(today);
const month = dateParts.find(part => part.type === 'month').value;
const day = dateParts.find(part => part.type === 'day').value;
const weekdayNames = { Sunday: '\u65e5\u66dc\u65e5', Monday: '\u6708\u66dc\u65e5', Tuesday: '\u706b\u66dc\u65e5', Wednesday: '\u6c34\u66dc\u65e5', Thursday: '\u6728\u66dc\u65e5', Friday: '\u91d1\u66dc\u65e5', Saturday: '\u571f\u66dc\u65e5' };
const weekday = dateParts.find(part => part.type === 'weekday').value;
const todayDate = ref('\u672c\u65e5\uff1a' + month + '\u6708' + day + '\u65e5' + weekdayNames[weekday]);





// =========================
// プロジェクト情報
// =========================

const projectName = ref("");

const lastEdited = ref("Not available");


// =========================
// メンバー情報
// =========================


const members = ref([]);
const currentUserId = ref(null);
const teamOptions = ref([]);
const projects = ref([]);
const selectedProjectId = ref(null);
const selectedTeamId = ref(null);
const isLoadingMembers = ref(false);
const isJoiningTeam = ref(false);
const teamListStatus = ref("idle");
const inviteCodeNotice = ref("");
const inviteCodeNoticeIsError = ref(false);
const isCopyingInviteCode = ref(false);
const memberError = ref("");
const memberNotice = ref("");
const selectedTeam = computed(() =>
  teamOptions.value.find(team => team.id === selectedTeamId.value) || null
);

const leaveTarget = ref(null);

function openLeaveDialog() {
  const user = auth.currentUser;
  if (!user || !selectedTeam.value || leaveTarget.value) return;
  leaveTarget.value = {
    id: selectedTeam.value.id,
    uid: user.uid,
    request: (path, options) => apiRequest(path, options, user),
  };
}

async function afterLeave(result) {
  const target = leaveTarget.value;
  leaveTarget.value = null;
  if (!target || result.team_id !== target.id || auth.currentUser?.uid !== target.uid) return;
  if (getSavedSelection()?.team_id === target.id) {
    try { localStorage.removeItem(`${registrationStorageKey(auth.currentUser)}:selected-project`); }
    catch { /* 保存領域にアクセスできない場合も、再取得した所属を使う。 */ }
  }
  if (editorModel?.state.teamId === target.id) {
    editorModel.dispose();
    editorModel = null;
    editorWindow = null;
  }
  clearProjectStatusCache();
  editorChoice.value = "";
  editorNotice.value = "";
  projectName.value = "";
  myTasks.value = myTasks.value.filter(task => task.teamId !== target.id);
  const loaded = await loadTeamMembers();
  if (auth.currentUser?.uid !== target.uid) return;
  memberNotice.value = result.deletion_pending
    ? "チームから脱退しました。関連データの削除を受け付けました。"
    : "チームから脱退しました。";
  if (loaded && !teamOptions.value.length) {
    await router.replace({ name: "ProjectRegister" });
    return;
  }
  await loadMyTasks();
}

function getSavedSelection() {
  const user = auth.currentUser;
  if (!user) return null;

  try {
    const raw = localStorage.getItem(`${registrationStorageKey(user)}:selected-project`);
    if (!raw) return null;

    const selection = JSON.parse(raw);
    if (Number.isSafeInteger(selection?.team_id) && selection.team_id > 0) {
      return selection;
    }

    console.warn("Saved project selection has no valid team id; using the first available team.");
  } catch (error) {
    // 保存していた選択を読めない場合も、現在所属するチームから選ぶ。
  }

  return null;
}

async function copyTextToClipboard(text) {
  if (window.isSecureContext && typeof navigator.clipboard?.writeText === "function") {
    await navigator.clipboard.writeText(text);
    return;
  }

  if (typeof document.execCommand !== "function") {
    throw new Error("This browser does not support clipboard copying.");
  }

  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);

  try {
    textarea.select();
    if (!document.execCommand("copy")) {
      throw new Error("Clipboard copy was rejected.");
    }
  } finally {
    textarea.remove();
  }
}

async function copySelectedInviteCode() {
  if (isCopyingInviteCode.value) return;

  const team = selectedTeam.value;
  const code = typeof team?.invite_code === "string" ? team.invite_code.trim() : "";
  if (!team || !code) {
    inviteCodeNotice.value = "招待コードを取得できませんでした。チーム情報を再読み込みしてください。";
    inviteCodeNoticeIsError.value = true;
    return;
  }

  const teamId = team.id;
  isCopyingInviteCode.value = true;
  inviteCodeNotice.value = "";
  inviteCodeNoticeIsError.value = false;

  try {
    await copyTextToClipboard(code);
    if (selectedTeamId.value === teamId) {
      inviteCodeNotice.value = "コピーしました";
    }
  } catch {
    if (selectedTeamId.value === teamId) {
      inviteCodeNotice.value = "招待コードをコピーできませんでした。ブラウザーのクリップボード権限を確認してください。";
      inviteCodeNoticeIsError.value = true;
    }
  } finally {
    isCopyingInviteCode.value = false;
  }
}

async function loadTeamMembers(preferredTeamId = null, preferredProjectId = null) {
  isLoadingMembers.value = true;
  teamListStatus.value = "loading";
  memberError.value = "";
  memberNotice.value = "";
  inviteCodeNotice.value = "";
  inviteCodeNoticeIsError.value = false;
  members.value = [];
  projects.value = [];
  selectedProjectId.value = null;
  selectedTeamId.value = null;

  try {
    currentUserId.value = (await apiRequest("/api/me")).id;
    const teams = await apiRequest("/api/teams");
    if (!Array.isArray(teams)) {
      throw new Error("Invalid team list response.");
    }

    teamOptions.value = teams;
    teamListStatus.value = "success";
    const orderedTeams = [...teams].sort((left, right) => left.id - right.id);
    const team = orderedTeams.find(item => item.id === preferredTeamId) || orderedTeams[0];
    if (!team) {
      selectedTeamId.value = null;
      members.value = [];
      return true;
    }

    selectedTeamId.value = team.id;
    const teamMembers = await apiRequest(`/api/teams/${team.id}/members`);
    if (!Array.isArray(teamMembers)) {
      throw new Error("Invalid team member list response.");
    }

    const avatarColors = ["#2563eb", "#0d9488", "#9333ea", "#ea580c"];
    members.value = teamMembers.map((member, index) => {
      const name = member.name || member.email || "Unknown member";
      const roleLabels = { owner: "Owner", member: "Member" };
      return {
        user_id: member.user_id,
        email: member.email,
        name,
        role: roleLabels[member.role] || member.role,
        color: avatarColors[index % avatarColors.length]
      };
    });
    const teamProjects = await apiRequest(`/api/teams/${team.id}/projects`);
    projects.value = Array.isArray(teamProjects) ? teamProjects : [];
    if (projects.value.some(project => project.id === preferredProjectId)) {
      selectedProjectId.value = preferredProjectId;
    } else {
      selectedProjectId.value = projects.value[0]?.id ?? null;
    }
    projectName.value = projects.value.find(project => project.id === selectedProjectId.value)?.name || "プロジェクトがありません";
    return true;
  } catch (error) {
    selectedTeamId.value = null;
    teamOptions.value = [];
    teamListStatus.value = "error";
    members.value = [];
    projects.value = [];
    selectedProjectId.value = null;
    memberError.value = error instanceof Error
      ? error.message
      : "Unable to load team members.";
    return false;
  } finally {
    isLoadingMembers.value = false;
  }
}

function selectProject(projectId) {
  selectedProjectId.value = projects.value.some(project => project.id === projectId) ? projectId : null;
  const project = projects.value.find(item => item.id === selectedProjectId.value);
  if (project) projectName.value = project.name;
}

async function joinTeam() {
  const inviteCode = window.prompt("チームの招待コードを入力してください");
  if (!inviteCode || !inviteCode.trim()) return;

  isJoiningTeam.value = true;
  memberError.value = "";
  memberNotice.value = "";
  try {
    currentUserId.value = (await apiRequest("/api/me")).id;
    const team = await apiRequest("/api/teams/join", {
      method: "POST",
      body: JSON.stringify({ invite_code: inviteCode.trim() })
    });
    const joiningUser = auth.currentUser;
    if (await loadTeamMembers(team.id)) {
      memberNotice.value = `${team.name} に参加しました。`;
    }
    await passwordSetup.value?.ensure(joiningUser);
  } catch (error) {
    memberError.value = error instanceof Error
      ? error.message
      : "Unable to join the team.";
  } finally {
    isJoiningTeam.value = false;
  }
}

onMounted(() => {
  const saved = getSavedSelection();
  loadTeamMembers(saved?.team_id, saved?.project_id);
});


// =========================
// ページ移動機能
// =========================

// プロジェクト一覧へ移動
function goToCodeSharing() {
  console.log("プロジェクト一覧ボタンがクリックされました");
  router.push({ name: 'CodeSharing' });
}


function goToRegistration() {
  router.push({ name: 'ProjectRegister', query: { mode: 'add' } });
}

// スケジュール画面へ移動
function goToSchedule() {
  router.push("/schedule");
}


// エディタ画面へ移動
const editorBusy = ref(false);
const editorChoice = ref("");
const editorChoices = computed(() => homeEditorChoices(myTasks.value, nearestTask.value));
const editorTarget = computed(() => editorChoices.value.length === 1 ? editorChoices.value[0]
  : editorChoices.value.find(task => task.id === editorChoice.value));
const editorNotice = ref("");
let editorModel, editorWindow, editorUser;
onBeforeUnmount(() => { editorModel?.dispose(); editorModel = null; });

async function goToEditor() {
  if (editorBusy.value || taskLoading.value) return;
  const target = editorTarget.value;
  const user = auth.currentUser;
  if (!target || !user) {
    editorNotice.value = !user ? "ログインしてください。" : taskError.value ||
      (editorChoices.value.length > 1 ? "編集する担当タスクを選択してください。" : "開ける担当タスクがありません。");
    return;
  }
  if (editorUser === user && editorWindow && !editorWindow.closed && editorModel?.state.editorUrl &&
      editorModel.state.taskId === target.id && editorModel.state.teamId === target.teamId &&
      editorModel.state.projectId === target.project_id) {
    editorWindow.focus();
    return;
  }
  // クリック中にタブを確保し、Homeで認可の定期更新を続ける。
  function prepareTab() {
    const opened = window.open("about:blank", "_blank");
    if (opened) {
      opened.opener = null;
      opened.document.title = "エディターを準備しています";
      opened.document.body.textContent = "エディターを準備しています。";
    }
    return opened;
  }
  let tab = prepareTab();
  if (!tab) { editorNotice.value = "エディターを開くには、このサイトのポップアップを許可してください。"; return; }
  editorModel?.dispose();
  const model = createBrowserWorkflow(() => !tab.closed && auth.currentUser === user ? user : null);
  editorModel = model;
  editorBusy.value = true;
  editorNotice.value = "エディターを準備しています。";
  const current = () => editorModel === model && !tab.closed && auth.currentUser === user &&
    editorTarget.value === target;
  try {
    const hooks = {
      beforePrompt: () => tab.close(),
      beforeSave: () => {
        const opened = prepareTab();
        if (!opened) return false;
        tab = opened;
      },
      saveFailed: () => tab.close()
    };
    const ensurePassword = purpose => passwordSetup.value?.ensure(user, purpose, hooks);
    if (!await ensurePassword('initialize') || !current()) {
      editorNotice.value = "エディターの準備を中止しました。";
      return;
    }
    const url = await prepareHomeEditor(model, target, current, () => ensurePassword('provision'));
    if (url && current()) {
      tab.location.replace(url);
      editorWindow = tab;
      editorUser = user;
      editorNotice.value = model.state.environment?.editor_password_application === 'pending'
        ? "このEditorは専用パスワードの反映待ちです。従来のパスワードを使用してください。接続中はHomeを開いたままにしてください。"
        : "エディターを開きました。接続を維持するため、このHome画面を開いたままにしてください。";
      return;
    }
    editorNotice.value = model.state.error || "対象タスクの担当・所属・準備状態を確認してください。";
  } catch {
    editorNotice.value = "エディターへの接続を確認できません。コード共有とレビューで準備結果を確認してください。";
  } finally {
    editorBusy.value = false;
    if (editorWindow !== tab) { tab.close(); model.dispose(); }
  }
}


// =========================
// ログアウト機能
// =========================

const isLoggingOut = ref(false);

async function handleLogout() {

  // 二重実行を防止
  if (isLoggingOut.value) return;

  // ログアウト確認
  const confirmLogout = window.confirm(
    "Log out?",
  );

  if (!confirmLogout) {
    return;
  }

  isLoggingOut.value = true;

  try {

    // Firebaseからログアウト
    await logoutCurrentUser();

    // ログイン画面へ移動
    await router.replace("/login");

  } catch {

    // 認証の生エラーをログへ出さず、固定メッセージだけを利用者に表示する。

    window.alert(
      "Logout failed. Please try again.",
    );

  } finally {

    isLoggingOut.value = false;

  }
}


</script>


<style scoped>

/* 全体設定 */
* {
  box-sizing: border-box;
}

.home-container {
  display: flex;

  width: 100%;
  max-width: none;
  height: 100vh;
  height: 100dvh;

  min-width: 0;
  min-height: 0;

  margin: 0;
  padding: 0;

  background: #f1f5f9;

  font-family:
    "Noto Sans JP",
    "Yu Gothic",
    sans-serif;

  overflow: hidden;
}


/* 共通ボタン */
button {
  cursor: pointer;
  font-family: inherit;
  transition:
    background 0.2s,
    transform 0.2s;
}

button:hover {
  filter: brightness(0.96);
}


/* =========================
   左側メニュー
========================= */

.left-panel {
  flex: 0 0 300px;
  width: 300px;
  max-width: 30%;

  height: 100%;
  min-height: 0;

  background: #ffffff;
  padding: 13px 18px;

  display: flex;
  flex-direction: column;
  align-items: flex-start;

  border-right: 1px solid #e2e8f0;

  overflow-y: auto;
}


/* 上部ボタン */
.top-buttons {
  display: flex;
  gap: 0;
  width: 100%;
  height: 33px;
  flex-shrink: 0;
}

.date-button {
  flex: 1;
  min-width: 0;
  height: 33px;

  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 5px 0 0 5px;
}

.other-button {
  width: 75px;
  height: 33px;

  background: #e2e8f0;
  border: 1px solid #cbd5e1;
  border-left: none;
  border-radius: 0 5px 5px 0;
}


/* 期限が最も近いもの */
.deadline-button {
  width: 100%;
  min-height: 143px;

  margin-top: 12px;
  flex-shrink: 0;

  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;

  gap: 8px;

  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 9px;

  color: #1e293b;
  font-size: 14px;
}

.card-title {
  font-size: 16px;
  font-weight: bold;
}


/* 期限が近いプロジェクト */
.progress-button {
  width: 100%;
  min-height: 100px;

  margin-top: 13px;
  flex-shrink: 0;

  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;

  gap: 9px;

  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 9px;

  font-size: 16px;
  font-weight: bold;
}


/* プロジェクト一覧 */
.project-list-button {
  width: 100%;
  min-height: 95px;

  margin-top: 12px;
  flex-shrink: 0;

  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;

  gap: 8px;

  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 9px;

  font-size: 16px;
  font-weight: bold;
}


/* エディタ */
.editor-button {
  width: 100%;
  min-height: 85px;

  margin-top: 16px;
  flex-shrink: 0;

  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;

  gap: 8px;

  background: #dbeafe;
  border: 1px solid #93c5fd;
  border-radius: 9px;

  font-size: 17px;
  font-weight: bold;
}


/* 小さい説明文字 */
.small-text {
  font-size: 11px;
  font-weight: normal;
  color: #64748b;
}


/* 左下の設定・ログアウトボタン */
.bottom-buttons {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;

  margin-top: auto;
  margin-bottom: 10px;
  padding-left: 7px;
  flex-shrink: 0;
}


/* 設定 */
.setting-button {
  width: 87px;
  height: 39px;
  flex: 0 0 87px;

  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
}


/* =========================
   中央部分
========================= */

.center-panel {
  flex: 1 1 0;

  min-width: 0;
  min-height: 0;

  height: 100%;

  background: #f1f5f9;

  overflow-y: auto;
  overflow-x: hidden;

  padding: 30px;
}


/* 中央部分の幅制限を解除 */
.center-content {
  width: 100%;
  max-width: none;
  min-width: 0;

  margin: 0;
}


/* =========================
   ホームヘッダー
========================= */

.home-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;

  margin-bottom: 25px;
  flex-wrap: wrap;
}

.home-header h1 {
  font-size: 27px;
  color: #1e293b;
  margin: 0;
}

.home-header p {
  color: #64748b;
  font-size: 13px;
  margin: 7px 0 0;
}


/* ヘッダー右側 */
.header-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.welcome-label {
  font-size: 11px;
  font-weight: bold;
  letter-spacing: 2px;

  color: #64748b;
  background: #e2e8f0;

  padding: 9px 13px;
  border-radius: 6px;
}


/* ログアウトボタン */
.logout-button {
  flex: 1;
  min-width: 0;
  height: 39px;
  padding: 8px 10px;

  background: #ef4444;
  color: #ffffff;

  border: none;
  border-radius: 6px;

  font-size: 13px;
  font-weight: bold;
  white-space: nowrap;
}

.logout-button:hover:not(:disabled) {
  background: #dc2626;
}

.logout-button:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.logout-button:focus-visible {
  outline: 3px solid rgba(239, 68, 68, 0.3);
  outline-offset: 3px;
}


/* =========================
   最近編集したプロジェクト
========================= */

.recent-project {
  width: 100%;

  background: #ffffff;
  padding: 24px;

  border: 1px solid #e2e8f0;
  border-radius: 12px;

  box-shadow:
    0 3px 10px rgba(15, 23, 42, 0.04);
}

.project-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}

.section-label {
  color: #64748b;
  font-size: 10px;
  letter-spacing: 1.5px;
  font-weight: bold;
}

.project-header h2 {
  margin: 9px 0 0;
  font-size: 21px;
  color: #1e293b;
  overflow-wrap: anywhere;
}

.status-badge {
  flex-shrink: 0;

  color: #15803d;
  background: #dcfce7;

  padding: 7px 11px;
  border-radius: 20px;

  font-size: 11px;
  font-weight: bold;
}

.project-description {
  color: #64748b;
  font-size: 12px;
  margin-top: 15px;
}

.project-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;

  margin-top: 12px;

  font-size: 12px;
  color: #64748b;
}

.project-meta strong {
  color: #334155;
  font-weight: 500;
}

.project-divider {
  height: 1px;
  background: #e2e8f0;
  margin: 20px 0;
}


/* =========================
   メンバー一覧
========================= */

.member-section {
  width: 100%;
}

.member-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}

.member-header h3 {
  margin: 0;
  color: #1e293b;
  font-size: 16px;
}

.member-header p {
  margin: 6px 0 0;
  color: #94a3b8;
  font-size: 11px;
}

.team-selector {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 110px;
  color: #94a3b8;
  font-size: 10px;
  font-weight: 700;
}

.team-selector select {
  max-width: 160px;
  padding: 6px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: white;
  color: #334155;
  font: inherit;
  font-size: 12px;
}

.invite-code-card {
  margin-top: 16px;
  padding: 14px;
  border: 1px solid #bfdbfe;
  border-radius: 9px;
  background: #eff6ff;
}

.invite-code-heading strong {
  color: #1e3a8a;
  font-size: 13px;
}

.invite-code-heading p,
.invite-code-notice {
  margin: 6px 0 0;
  color: #475569;
  font-size: 12px;
}

.invite-code-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
}

.invite-code-row code {
  min-width: 0;
  overflow-wrap: anywhere;
  padding: 7px 9px;
  border: 1px solid #dbeafe;
  border-radius: 6px;
  background: #ffffff;
  color: #1e293b;
  font-size: 13px;
}

.invite-copy-button {
  flex-shrink: 0;
  padding: 7px 11px;
  border: 0;
  border-radius: 6px;
  background: #2563eb;
  color: #ffffff;
  font: inherit;
  font-size: 12px;
  font-weight: 700;
}

.invite-copy-button:disabled {
  cursor: wait;
  opacity: 0.7;
}

.invite-code-error {
  margin: 8px 0 0;
  color: #b91c1c;
  font-size: 12px;
}

.member-count {
  flex-shrink: 0;

  color: #2563eb;
  background: #eff6ff;

  padding: 6px 11px;
  border-radius: 20px;

  font-size: 12px;
  font-weight: bold;
}


/* メンバーリスト */
.member-list {
  display: flex;
  flex-direction: column;
  gap: 13px;

  margin-top: 20px;
}

.member-item {
  display: flex;
  align-items: center;
  gap: 12px;

  padding: 9px;

  background: #f8fafc;
  border: 1px solid #f1f5f9;
  border-radius: 8px;
}

.member-avatar {
  width: 40px;
  height: 40px;

  flex-shrink: 0;

  border-radius: 50%;

  display: flex;
  justify-content: center;
  align-items: center;

  color: #ffffff;
  font-size: 16px;
  font-weight: bold;
}

.member-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.member-info strong {
  font-size: 13px;
  color: #334155;
}

.member-info span {
  font-size: 11px;
  color: #64748b;
}

.empty-members {
  color: #94a3b8;
  font-size: 13px;
  padding: 15px 0;
}

.member-message {
  color: #64748b;
  font-size: 12px;
  margin: 10px 0;
}

.member-error {
  color: #b91c1c;
}


/* メンバー追加ボタン */
.add-member-button {
  width: 100%;
  height: 43px;

  margin-top: 18px;

  background: #2563eb;
  color: #ffffff;

  border: none;
  border-radius: 7px;

  font-size: 13px;
  font-weight: bold;
}

.add-member-button:disabled {
  cursor: wait;
  opacity: 0.7;
}

.leave-team-button {
  margin: 12px 0 0 12px;
  padding: 7px 10px;
  background: white;
  color: #9f2525;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
}

.add-member-button:hover {
  background: #1d4ed8;
}

.plus-icon {
  font-size: 18px;
  margin-right: 5px;
}


/* =========================
   クイックアクセス
========================= */

.quick-access {
  margin-top: 25px;
  padding-bottom: 20px;
}

.quick-access h3 {
  color: #1e293b;
  font-size: 16px;
  margin: 0 0 14px;
}

.quick-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.quick-card {
  min-width: 0;
  min-height: 90px;

  padding: 13px;

  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;

  gap: 5px;

  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 9px;

  text-align: left;
}

.quick-card:hover {
  background: #eff6ff;
  border-color: #93c5fd;
}

.quick-icon {
  color: #2563eb;
  font-size: 21px;
}

.quick-card strong {
  color: #334155;
  font-size: 13px;
}

.quick-card small {
  color: #94a3b8;
  font-size: 10px;
}


/* =========================
   画面幅への対応
========================= */

@media (max-width: 1100px) {

  .left-panel {
    flex-basis: 240px;
    width: 240px;
    padding: 12px;
  }

  .center-panel {
    padding: 20px;
  }

  .home-header h1 {
    font-size: 23px;
  }

  .recent-project {
    padding: 18px;
  }
}


/* 高さが小さい画面 */
@media (max-height: 650px) {

  .center-panel {
    padding-top: 15px;
    padding-bottom: 15px;
  }

  .home-header {
    margin-bottom: 15px;
  }

  .home-header h1 {
    font-size: 22px;
  }

  .recent-project {
    padding: 16px;
  }

  .project-divider {
    margin: 12px 0;
  }

  .member-list {
    gap: 7px;
    margin-top: 12px;
  }

  .member-item {
    padding: 6px;
  }

  .member-avatar {
    width: 32px;
    height: 32px;
  }

  .add-member-button {
    height: 36px;
    margin-top: 12px;
  }

  .quick-access {
    margin-top: 15px;
  }

  .quick-card {
    min-height: 70px;
  }
}


/* スマートフォン対応 */
@media (max-width: 700px) {

  .home-container {
    height: auto;
    min-height: 100dvh;
    flex-wrap: wrap;
    overflow-y: auto;
    overflow-x: hidden;
  }

  .left-panel {
    flex-basis: 150px;
    width: 150px;
    padding: 8px;
  }

  .deadline-button {
    font-size: 11px;
    min-height: 120px;
  }

  .progress-button,
  .project-list-button {
    font-size: 12px;
  }

  .editor-button {
    width: 100%;
  }

  .center-panel {
    flex: 1 1 calc(100% - 120px);
    padding: 12px;
  }

  .chat-panel {
    flex: 1 0 100%;
    width: 100%;
    min-width: 0;
  }

  .home-header h1 {
    font-size: 20px;
  }

  .welcome-label {
    display: none;
  }

  .header-actions {
    gap: 6px;
  }

  .bottom-buttons {
    gap: 5px;
    padding-left: 0;
  }

  .setting-button {
    flex: 1 1 0;
    width: auto;
    min-width: 0;
    font-size: 11px;
  }

  .logout-button {
    flex: 1 1 0;
    padding: 6px 3px;
    font-size: 10px;
  }

  .recent-project {
    padding: 12px;
  }

  .project-header h2 {
    font-size: 16px;
  }
}

.my-task-panel { margin-top: 20px; padding: 20px; background: white; border: 1px solid #e2e8f0; border-radius: 12px; color: #334155; text-align: left; }
.my-task-header { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.my-task-header h3 { margin: 0; font-size: 16px; }
.my-task-header button { background: white; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px; color: #475569; }
.my-task-summary { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 16px; }
.my-task-summary div { background: #eff6ff; border-radius: 8px; padding: 10px; font-size: 12px; }
.my-task-summary strong { display: block; font-size: 24px; color: #2563eb; }
.my-progress-track { height: 9px; background: #e2e8f0; border-radius: 9px; overflow: hidden; margin-bottom: 14px; }
.my-progress-track div { height: 100%; background: #16a34a; }
.my-task-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 0; border-bottom: 1px solid #e2e8f0; font-size: 13px; }
.my-task-row div { min-width: 0; overflow-wrap: anywhere; }
.my-task-row small { display: block; color: #64748b; margin-top: 4px; }
.my-task-row span { flex-shrink: 0; font-weight: bold; }
.overdue, .my-task-row small.overdue { color: #dc2626; font-weight: bold; }
.my-schedule-button { width: 100%; margin-top: 14px; padding: 10px; background: #2563eb; color: white; border: 0; border-radius: 7px; }

</style>
