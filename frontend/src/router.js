import { createRouter, createWebHistory } from 'vue-router'
import { onAuthStateChanged } from 'firebase/auth'
import { auth } from './firebase'

// 各画面の読み込み
import Home from './components/Home.vue'
import Login from './components/Login.vue'
import schedule from './components/schedule.vue'
import Editor from './components/Editor.vue'
import CodeSharing from './components/CodeSharing.vue'
import ProjectRegister from './components/ProjectRegister.vue'

// プロジェクト確認機能
import {
  checkUserHasProjects,
  clearProjectStatusCache,
  getUserTeams,
  inspectRegistration
} from './services/projectSetup'

// ルート設定
const routes = [
  {
    path: '/',
    name: 'Home',
    component: Home,
    meta: { requiresAuth: true }
  },
  {
    path: '/login',
    name: 'Login',
    component: Login
  },
  {
    path: '/project-register',
    name: 'ProjectRegister',
    component: ProjectRegister,
    meta: { requiresAuth: true }
  },
  {
    path: '/schedule',
    name: 'schedule',
    component: schedule,
    meta: { requiresAuth: true }
  },
  {
    path: '/Editor',
    name: 'Editor',
    component: Editor,
    meta: { requiresAuth: true }
  },
  {
    path: '/CodeSharing',
    name: 'CodeSharing',
    component: CodeSharing,
    meta: { requiresAuth: true }
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/'
  }
]

// Vue Routerの作成
const router = createRouter({
  history: createWebHistory(),
  routes
})

// Firebaseの認証状態
let currentUser = null
let authInitialized = false
let resolveAuthReady

// 認証状態の変更を検出する番号
let authVersion = 0

// 初回認証確認を待機するPromise
const authReady = new Promise((resolve) => {
  resolveAuthReady = resolve
})

// ログイン・ログアウト状態を監視
onAuthStateChanged(auth, (user) => {
  currentUser = user

  authVersion += 1
  clearProjectStatusCache()

  if (!authInitialized) {
    authInitialized = true
    resolveAuthReady()
  }
}, () => {
  currentUser = null

  authVersion += 1
  clearProjectStatusCache()

  if (!authInitialized) {
    authInitialized = true
    resolveAuthReady()
  }
})

// 画面遷移前の認証・プロジェクト確認
router.beforeEach(async (to) => {
  await authReady

  // 未ログインの場合
  if (to.meta.requiresAuth && !currentUser) {
    return { name: 'Login' }
  }

  // ログイン済みの場合
  if (to.name === 'Login' && currentUser) {
    return { name: 'Home' }
  }

  // 認証が不要な画面
  if (!to.meta.requiresAuth) {
    return true
  }

  const checkingUser = currentUser
  const checkingVersion = authVersion

  const authChanged = () => {
    return (
      authVersion !== checkingVersion ||
      auth.currentUser?.uid !== checkingUser.uid
    )
  }

  try {
    // APIで最新の登録状況を確認
    const hasProjects =
      await checkUserHasProjects(checkingUser)

    // 認証状態が変更された場合
    if (authChanged()) {
      return auth.currentUser
        ? { name: 'Home' }
        : { name: 'Login' }
    }

    // 保存済み登録情報の妥当性を確認
    const registration =
      inspectRegistration(checkingUser)

    const recoveryRequired =
      registration.status === 'invalid' ||
      registration.status === 'unavailable'

    // 破損情報・読み取り不能への対応
    if (recoveryRequired) {
      // 登録済みProjectが確認できた場合は
      // HomeやEditorなどへのアクセスを許可する
      if (
        hasProjects &&
        to.name !== 'ProjectRegister'
      ) {
        return true
      }

      // 登録画面では安全な復旧処理を表示する
      const recoveryQuery = {
        ...(
          to.query.mode === 'add' && hasProjects
            ? { mode: 'add' }
            : {}
        ),
        recovery: '1'
      }

      // 同じ復旧画面への無限遷移を防止
      if (
        to.name === 'ProjectRegister' &&
        to.query.recovery === '1' &&
        to.query.checkError !== '1' &&
        (to.query.mode === 'add') ===
          (recoveryQuery.mode === 'add')
      ) {
        return true
      }

      return {
        name: 'ProjectRegister',
        query: recoveryQuery,
        replace: true
      }
    }

    // 正常な初回登録情報が残っている場合
    if (
      registration.status === 'valid' &&
      registration.operation.initialRegistration === true
    ) {
      if (
        to.name !== 'ProjectRegister' ||
        to.query.mode === 'add' ||
        to.query.checkError === '1' ||
        to.query.recovery === '1'
      ) {
        return {
          name: 'ProjectRegister',
          replace: true
        }
      }

      return true
    }

    // チーム未所属ユーザーにもHomeから作成画面への導線を提供する
    if (!hasProjects && to.name === 'Home') {
      const teams = await getUserTeams(checkingUser)

      if (authChanged()) {
        return auth.currentUser
          ? { name: 'Home' }
          : { name: 'Login' }
      }

      if (teams.length === 0) {
        return true
      }
    }

    // プロジェクト登録済み
    if (hasProjects) {
      if (to.name === 'ProjectRegister') {
        if (to.query.mode !== 'add') {
          // 正常な旧形式の登録情報も再開可能
          if (registration.status !== 'valid') {
            return { name: 'Home' }
          }

          if (
            to.query.checkError === '1' ||
            to.query.recovery === '1'
          ) {
            return {
              name: 'ProjectRegister',
              replace: true
            }
          }

          return true
        }

        // 追加登録画面のエラー状態から復旧
        if (
          to.query.checkError === '1' ||
          to.query.recovery === '1'
        ) {
          return {
            name: 'ProjectRegister',
            query: { mode: 'add' },
            replace: true
          }
        }
      }

      return true
    }

    // プロジェクト未登録の場合
    if (
      to.name !== 'ProjectRegister' ||
      to.query.mode === 'add'
    ) {
      return { name: 'ProjectRegister' }
    }

    // 通信エラー・復旧状態から正常に戻った場合
    if (
      to.query.checkError === '1' ||
      to.query.recovery === '1'
    ) {
      return {
        name: 'ProjectRegister',
        replace: true
      }
    }

    return true

  } catch (error) {
    // 認証状態が変更された場合
    if (authChanged()) {
      return auth.currentUser
        ? { name: 'Home' }
        : { name: 'Login' }
    }

    console.error(
      'プロジェクト情報の確認に失敗しました。'
    )

    // API確認に失敗した場合は
    // 未登録と判断せず、安全な確認画面へ誘導する
    if (
      to.name !== 'ProjectRegister' ||
      to.query.checkError !== '1'
    ) {
      return {
        name: 'ProjectRegister',
        query: {
          ...(
            to.name === 'ProjectRegister' &&
            to.query.mode === 'add'
              ? { mode: 'add' }
              : {}
          ),
          ...(
            to.query.recovery === '1'
              ? { recovery: '1' }
              : {}
          ),
          checkError: '1'
        },
        replace: true
      }
    }

    // 同じエラー画面への無限遷移を防止
    return true
  }
})

export default router