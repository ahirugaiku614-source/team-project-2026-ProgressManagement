<template>
  <div class="home-container">

    <!-- 左側メニュー -->
    <aside class="left-panel">

      <div class="top-buttons">
        <button class="date-button">
          本日：{{ todayLabel }}
        </button>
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
      <button
        class="editor-button"
        @click="goToEditor"
      >
        <span>エディタへ</span>
        <span class="small-text">コードの作成・編集</span>
      </button>

      <!-- 左下の設定・ログアウトボタン -->
      <div class="bottom-buttons">
        <button class="setting-button">
          設定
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

              <span class="member-count">
                {{ members.length }} 人
              </span>
            </div>


            <!-- メンバー表示 -->
            <div class="member-list">

              <div
                v-for="member in members"
                :key="member.id"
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
                まだメンバーが登録されていません。
              </div>

            </div>


            <!-- メンバー追加 -->
            <button
              class="add-member-button"
              @click="addMember"
            >
              <span class="plus-icon">＋</span>
              メンバーを追加
            </button>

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
    <CommunicationPanel />

  </div>
</template>


<script setup>
import { ref, computed, onMounted } from "vue";
import { getCurrentUser, getTeams, getProjects, getTasks, filterMyTasks, calculateProgress, STATUS_LABELS, STATUS_COLORS } from "../services/taskApi";
import { buildCodeSharingEditorRoute } from "../services/editorNavigation.mjs";
import { useRouter } from "vue-router";
import { logoutCurrentUser } from "../services/logout";
import CommunicationPanel from "./CommunicationPanel.vue";

const router = useRouter();

const myTasks = ref([]);
const taskLoading = ref(false);
const taskError = ref("");
const todayLabel = computed(() => new Intl.DateTimeFormat("ja-JP", {
  month: "long", day: "numeric", weekday: "long"
}).format(new Date()));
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


// =========================
// プロジェクト情報
// =========================

const projectName = ref("画面表示エラーの解決方法");

const lastEdited = ref("2026年11月9日");


// =========================
// メンバー情報
// =========================

const members = ref([
  {
    id: 1,
    name: "伊藤",
    role: "管理者",
    color: "#2563eb"
  },
  {
    id: 2,
    name: "田中",
    role: "メンバー",
    color: "#0d9488"
  },
  {
    id: 3,
    name: "佐藤",
    role: "メンバー",
    color: "#9333ea"
  }
]);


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


// エディタ画面（コード共有・code-server導線）へ移動
function goToEditor() {
  router.push(buildCodeSharingEditorRoute(myTasks.value, nearestTask.value));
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
    "ログアウトしますか？"
  );

  if (!confirmLogout) {
    return;
  }

  isLoggingOut.value = true;

  try {

    // 本人のEditor接続の失効確定後にFirebaseからログアウトする。
    await logoutCurrentUser();

    // ログイン画面へ移動
    await router.replace("/login");

  } catch {

    // 認証の生エラーをログへ出さず、固定メッセージだけを利用者に表示する。

    window.alert(
      "編集接続の失効またはログアウトを確認できません。完了扱いにせず、接続状態を確認してください。"
    );

  } finally {

    isLoggingOut.value = false;

  }
}


// =========================
// メンバー追加機能
// =========================

function addMember() {

  const name = window.prompt(
    "追加するメンバーの名前を入力してください"
  );

  // キャンセル・空欄の場合
  if (!name || !name.trim()) {
    return;
  }

  const trimmedName = name.trim();

  // 同じ名前の重複登録を防止
  const exists = members.value.some(
    member => member.name === trimmedName
  );

  if (exists) {
    window.alert(
      "このメンバーはすでに登録されています。"
    );
    return;
  }

  // メンバーを追加
  members.value.push({
    id: Date.now(),
    name: trimmedName,
    role: "メンバー",
    color: "#2563eb"
  });

  window.alert(
    trimmedName + " さんをメンバーに追加しました。"
  );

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
    padding: 12px;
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

/* 自分の担当作業 */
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
