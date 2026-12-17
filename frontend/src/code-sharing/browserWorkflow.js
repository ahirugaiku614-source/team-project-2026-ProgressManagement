import { reactive } from 'vue'
import { auth } from '../firebase'
import { createApi } from './api.mjs'
import { createWorkflow, initialState } from './workflow.mjs'
import { localOrigin } from './localFiles.mjs'

export function createBrowserWorkflow(getUser = () => auth.currentUser) {
  const request = createApi({ base: import.meta.env.VITE_API_BASE_URL || '',
    getToken: async () => getUser()?.getIdToken() ?? null })
  let storage = null
  try { storage = window.sessionStorage } catch { /* 永続化不能時はworkflowが準備を中断する。 */ }
  return createWorkflow({ request, state: reactive(initialState()), storage, confirm: message => window.confirm(message),
    allowLocalFiles: localOrigin(window.location.origin, import.meta.env.VITE_API_BASE_URL) })
}
