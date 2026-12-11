import { auth } from '../firebase'
import { signOut } from 'firebase/auth'
import { apiRequest } from './api'
import { logoutWithEditorRevocation } from './editorLogout.mjs'

export function logoutCurrentUser() {
  const user = auth.currentUser
  return logoutWithEditorRevocation({
    currentUid: () => auth.currentUser?.uid,
    revoke: () => apiRequest('/api/editor-sessions/logout', {
      method: 'POST', body: '{}', signal: AbortSignal.timeout(15000),
    }, user),
    signOut: () => signOut(auth),
  })
}
