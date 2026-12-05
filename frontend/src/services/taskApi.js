import { apiRequest } from './api'

// 中央サーバー(TLSリバースプロキシ)およびViteプロキシの双方で動作するよう、
// 共通の apiRequest（相対 /api/... 既定・Firebase Bearer認証・競合検査付き）を利用する。

// ログインユーザーの取得
export function getCurrentUser() {
  return apiRequest('/api/me')
}

// 所属チーム一覧
export function getTeams() {
  return apiRequest('/api/teams')
}

// プロジェクト一覧
export function getProjects(teamId) {
  return apiRequest(`/api/teams/${teamId}/projects`)
}

// チームメンバー一覧
export function getMembers(teamId) {
  return apiRequest(`/api/teams/${teamId}/members`)
}

// タスク一覧
export function getTasks(teamId, projectId = null) {
  const query = projectId == null
    ? ''
    : `?project_id=${encodeURIComponent(projectId)}`

  return apiRequest(`/api/teams/${teamId}/tasks${query}`)
}

// タスクの新規作成
export function createTask(teamId, task) {
  return apiRequest(`/api/teams/${teamId}/tasks`, {
    method: 'POST',
    body: JSON.stringify(task)
  })
}

// タスクの更新
export function updateTask(teamId, taskId, task) {
  return apiRequest(`/api/teams/${teamId}/tasks/${taskId}`, {
    method: 'PUT',
    body: JSON.stringify(task)
  })
}

// タスクの削除
export function deleteTask(teamId, taskId) {
  return apiRequest(`/api/teams/${teamId}/tasks/${taskId}`, {
    method: 'DELETE'
  })
}

// 自分の担当タスクを抽出
export function filterMyTasks(tasks, userId) {
  return tasks.filter(
    task => task.assignee_id != null &&
      userId != null &&
      String(task.assignee_id) === String(userId)
  )
}

// ステータスの日本語変換
export const STATUS_LABELS = {
  TODO: '未着手',
  IN_PROGRESS: '作業中',
  DONE: '完了'
}

// ステータスごとの色
export const STATUS_COLORS = {
  TODO: '#94a3b8',
  IN_PROGRESS: '#3b82f6',
  DONE: '#16a34a'
}

// 進捗率の計算
export function calculateProgress(tasks) {
  if (tasks.length === 0) return 0

  const completed = tasks.filter(
    task => task.status === 'DONE'
  ).length

  return Math.round(completed / tasks.length * 100)
}
