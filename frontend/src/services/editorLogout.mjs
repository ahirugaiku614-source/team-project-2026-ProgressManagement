// サーバー側の確定失効を確認してからFirebaseの本人情報を破棄する。
export async function logoutWithEditorRevocation({ revoke, signOut, currentUid }) {
  const uid = currentUid()
  if (!uid) throw new Error('ログイン情報を確認できません。')
  const result = await revoke()
  if (result?.state !== 'REVOKED' || currentUid() !== uid) {
    throw new Error('編集接続の失効を確認できません。')
  }
  await signOut()
}
