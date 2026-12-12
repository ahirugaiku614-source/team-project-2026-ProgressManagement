export const editorPasswordEndpoint = '/api/me/editor-password'

export function checkEditorPassword(value, confirmation) {
  if ([...value].length < 12 || [...value].length > 128 || new TextEncoder().encode(value).length > 512)
    return '12〜128文字で入力してください。'
  if (value !== value.trim() || /[\p{C}\p{Z}]/u.test(value.replaceAll(' ', '')))
    return '先頭・末尾の空白と非表示文字は使用できません。'
  if (value !== confirmation) return '確認入力と一致しません。'
  return ''
}

export function passwordAction(status, purpose) {
  if (typeof status?.configured !== 'boolean' || !Number.isSafeInteger(status.version) ||
      status.version < 0 || !Number.isSafeInteger(status.available) || status.available < 0)
    throw new Error('Editor専用パスワードの状態を確認できません。')
  if (!status.configured) return 'initialize'
  if (purpose === 'manage') return 'reset'
  if (purpose === 'provision' && status.available === 0) return 'refill'
  return null
}
