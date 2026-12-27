import { reactive } from 'vue'
import { auth } from '../firebase'
import { API_BASE_URL } from './taskApi'

export const revisions = reactive(new Map())
const pending = new Map()

async function request(path, options = {}, uid = auth.currentUser?.uid) {
  const account = auth.currentUser
  if (!uid || uid !== account?.uid) throw new Error('再ログインしてください。')
  const token = await account.getIdToken()
  const response = await fetch(API_BASE_URL + path, {
    ...options, signal: AbortSignal.timeout(30000),
    headers: { Authorization: 'Bearer ' + token }
  })
  if (auth.currentUser?.uid !== uid) throw new Error('再ログインしてください。')
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new Error(typeof data?.detail === 'string' ? data.detail : '画像の通信に失敗しました。')
  }
  if (response.status === 204) return null
  return { blob: await response.blob(), version: response.headers.get('X-Avatar-Version') }
}

export function readAvatar(id) {
  const key = [auth.currentUser?.uid, id, revisions.get(id)].join('/')
  if (!pending.has(key)) {
    pending.set(key, request('/api/users/' + id + '/avatar').finally(() => pending.delete(key)))
  }
  return pending.get(key)
}

export async function changeAvatar(user, file) {
  const version = file ? Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('') : null
  const matches = result => file ? result?.version?.replaceAll('-', '') === version : result === null
  let result
  try {
    result = await request('/api/me/avatar' + (file ? '?version=' + version : ''),
      file ? { method: 'PUT', body: file } : { method: 'DELETE' }, user.firebase_uid)
    if (!matches(result)) throw new Error('保存結果を確認できません。')
  } catch (err) {
    result = await request('/api/users/' + user.id + '/avatar', {}, user.firebase_uid)
      .catch(() => { throw new Error('保存結果が不明です。通信を確認して再度お試しください。') })
    if (!matches(result)) throw err
  }
  revisions.set(user.id, (revisions.get(user.id) || 0) + 1)
  return result
}
