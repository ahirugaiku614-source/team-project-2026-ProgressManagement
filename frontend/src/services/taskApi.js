import { auth } from '../firebase'

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ||
  'http://localhost:8000'
).replace(/\/+$/, '')

// API通信の共通処理
async function apiRequest(path, options = {}) {
  const user = auth.currentUser

  if (!user) {
    throw new Error('ログインしてください。')
  }

  const token = await user.getIdToken()

  let response

  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers: {
        ...options.headers,
        Authorization: `Bearer ${token}`,
        ...(options.body
          ? { 'Content-Type': 'application/json' }
          : {})
      }
    })
  } catch {
    throw new Error(
      'サーバーに接続できません。Dockerの起動状態を確認してください。'
    )
  }

  if (!response.ok) {
    const data = await response.json().catch(() => null)

    let message = `通信エラー (${response.status})`

    if (typeof data?.detail === 'string') {
      message = data.detail
    } else if (Array.isArray(data?.detail)) {
      message = data.detail.map(item => item.msg).join('\n')
    }

    throw new Error(message)
  }

  if (response.status === 204) {
    return null
  }

  const body = await response.text()

  return body ? JSON.parse(body) : null
}

// ログインユーザーの取得
export function getCurrentUser() {
  return apiRequest('/api/me')
}

export function validateName(value) {
  const name = value.trim()
  if (!name || [...name].length > 50 || /[\x00-\x1f\x7f]/.test(name)) {
    throw new Error('名前は制御文字を除く1〜50文字で入力してください。')
  }
  return name
}

export async function saveName(value, uid) {
  const name = validateName(value)
  if (!uid || auth.currentUser?.uid !== uid) throw new Error('再ログインしてください。')
  const user = await apiRequest('/api/me', {
    method: 'PATCH',
    body: JSON.stringify({ name })
  })
  if (user?.firebase_uid !== uid || user.name !== name || auth.currentUser?.uid !== uid) {
    throw new Error('保存結果を確認できませんでした。')
  }
  return user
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

// 個人のコードファイル一覧
export function getFiles() {
  return apiRequest('/api/files')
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
