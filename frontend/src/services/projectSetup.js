
import { auth } from '../firebase'
import { API_BASE_URL, apiRequest } from './api'

// API接続先とユーザーごとに登録情報を分離
export function registrationStorageKey(user) {
  return [
    'team-project-registration-v1',
    API_BASE_URL || window.location.origin,
    user.uid
  ].join(':')
}

// UUID形式の操作IDを確認
const uuidPattern =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function isValidRequestKey(value) {
  return (
    typeof value === 'string' &&
    uuidPattern.test(value)
  )
}

// 有効なIDか確認
function isValidId(value) {
  return (
    Number.isSafeInteger(value) &&
    value > 0
  )
}

// 登録名の妥当性を確認
function isValidName(value) {
  return (
    typeof value === 'string' &&
    value.trim().length > 0 &&
    value.length <= 100
  )
}

// 保存済み登録情報の共通検証
// この関数では保存情報の変更・削除を行わない
export function inspectRegistration(user) {
  if (!user?.uid) {
    return {
      status: 'unavailable',
      operation: null,
      reason: 'ログイン情報を確認できません。'
    }
  }

  let raw

  try {
    raw = localStorage.getItem(
      registrationStorageKey(user)
    )
  } catch {
    return {
      status: 'unavailable',
      operation: null,
      reason: '保存済みの登録情報を読み取れません。'
    }
  }

  if (raw === null) {
    return {
      status: 'none',
      operation: null,
      reason: ''
    }
  }

  const invalid = (reason) => ({
    status: 'invalid',
    operation: null,
    reason
  })

  let operation

  try {
    operation = JSON.parse(raw)
  } catch {
    return invalid(
      '保存済みの登録情報のJSON形式が不正です。'
    )
  }

  if (
    !operation ||
    typeof operation !== 'object' ||
    Array.isArray(operation)
  ) {
    return invalid(
      '保存済みの登録情報の形式が不正です。'
    )
  }

  // initialRegistrationが存在しない旧形式は許容する
  if (
    Object.prototype.hasOwnProperty.call(
      operation,
      'initialRegistration'
    ) &&
    typeof operation.initialRegistration !== 'boolean'
  ) {
    return invalid(
      '初回登録の識別情報が不正です。'
    )
  }

  if (!['create', 'join'].includes(operation.mode)) {
    return invalid(
      '保存済みの登録方法が不正です。'
    )
  }

  if (!isValidRequestKey(operation.projectKey)) {
    return invalid(
      '保存済みのプロジェクト操作IDが不正です。'
    )
  }

  if (!isValidName(operation.projectName)) {
    return invalid(
      '保存済みのプロジェクト名が不正です。'
    )
  }

  if (typeof operation.projectDescription !== 'string') {
    return invalid(
      '保存済みのプロジェクト説明が不正です。'
    )
  }

  if (operation.mode === 'create') {
    if (!isValidRequestKey(operation.teamKey)) {
      return invalid(
        '保存済みのチーム操作IDが不正です。'
      )
    }

    if (!isValidName(operation.teamName)) {
      return invalid(
        '保存済みのチーム名が不正です。'
      )
    }

    if (typeof operation.teamDescription !== 'string') {
      return invalid(
        '保存済みのチーム説明が不正です。'
      )
    }
  }

  if (
    operation.teamId !== null &&
    !isValidId(operation.teamId)
  ) {
    return invalid(
      '保存済みのチームIDが不正です。'
    )
  }

  if (
    operation.mode === 'join' &&
    !isValidId(operation.teamId)
  ) {
    return invalid(
      '参加済みチームの情報が不正です。'
    )
  }

  return {
    status: 'valid',
    operation,
    reason: '',
    isLegacy:
      typeof operation.initialRegistration === 'undefined'
  }
}

// 正常な未完了登録情報が存在するか確認
export function hasPendingRegistration(user) {
  return inspectRegistration(user).status === 'valid'
}

// 正常な初回登録の未完了情報が存在するか確認
export function hasPendingInitialRegistration(user) {
  const result = inspectRegistration(user)

  return (
    result.status === 'valid' &&
    result.operation.initialRegistration === true
  )
}

// 認証状態や登録状況の変更を検出するための世代番号
let statusVersion = 0

// 確認処理が現在も有効か確認する
function assertCurrentUser(user, version) {
  if (
    auth.currentUser?.uid !== user.uid ||
    version !== statusVersion
  ) {
    throw new Error(
      'ログイン状態または登録状況が変更されました。'
    )
  }
}

// APIから取得した一覧データを確認する
function validateList(data, label) {
  if (!Array.isArray(data)) {
    throw new Error(`${label}の取得データが不正です。`)
  }

  for (const item of data) {
    if (
      !item ||
      !Number.isSafeInteger(item.id) ||
      item.id <= 0
    ) {
      throw new Error(`${label}のIDが不正です。`)
    }
  }

  return data
}

// ログインユーザーの所属チームを取得する
export async function getUserTeams(
  user = auth.currentUser
) {
  if (!user) {
    throw new Error('ログイン情報を確認できません。')
  }

  // PostgreSQLにユーザー情報を同期
  await apiRequest('/api/me', {}, user)

  const teams = await apiRequest(
    '/api/teams',
    {},
    user
  )

  return validateList(teams, 'チーム一覧')
}

// 指定したチームのプロジェクト一覧を取得する
export async function getTeamProjects(
  teamId,
  user = auth.currentUser
) {
  if (
    !Number.isSafeInteger(teamId) ||
    teamId <= 0
  ) {
    throw new Error('チームIDが不正です。')
  }

  const projects = await apiRequest(
    `/api/teams/${teamId}/projects`,
    {},
    user
  )

  return validateList(
    projects,
    'プロジェクト一覧'
  )
}

// ログインユーザーにプロジェクトが登録されているか確認
export async function checkUserHasProjects(user) {
  if (!user) {
    throw new Error('ログイン情報を確認できません。')
  }

  const version = statusVersion

  assertCurrentUser(user, version)

  const teams = await getUserTeams(user)

  assertCurrentUser(user, version)

  for (const team of teams) {
    const projects = await getTeamProjects(
      team.id,
      user
    )

    assertCurrentUser(user, version)

    if (projects.length > 0) {
      return true
    }
  }

  assertCurrentUser(user, version)

  // 正常に確認でき、プロジェクトが存在しない場合のみfalse
  return false
}

// 古い確認処理の結果を無効化する
export function clearProjectStatusCache() {
  statusVersion += 1
}
