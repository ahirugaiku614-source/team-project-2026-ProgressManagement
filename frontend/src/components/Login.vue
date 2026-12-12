
<template>
  <div class="auth-container">
    <h2>{{ reauthUser ? 'アカウントの本人確認' : isSignUp ? '新規アカウント登録' : 'ログイン' }}</h2>

    <form @submit.prevent="handleSubmit" class="auth-form">
      <div class="form-group">
        <label for="auth-email">メールアドレス</label>
        <input
          id="auth-email"
          type="email"
          v-model="email"
          :readonly="Boolean(reauthUser)"
          required
          autocomplete="email"
          placeholder="example@test.com"
          :disabled="isLoading"
        />
      </div>

      <div class="form-group">
        <label for="auth-password">パスワード</label>
        <input
          id="auth-password"
          type="password"
          v-model="password"
          required
          :autocomplete="isSignUp ? 'new-password' : 'current-password'"
          placeholder="6文字以上"
          :disabled="isLoading"
        />
      </div>

      <button
        type="submit"
        class="submit-btn"
        :disabled="isLoading"
      >
        {{
          isLoading
            ? '処理中...'
            : isSignUp
              ? '新規登録'
              : reauthUser ? '本人確認' : 'ログイン'
        }}
      </button>
    </form>

    <div v-if="!reauthUser" class="toggle-mode">
      <button
        type="button"
        @click="toggleMode"
        :disabled="isLoading"
      >
        {{
          isSignUp
            ? 'すでにアカウントをお持ちの方（ログインへ）'
            : '新規登録はこちら'
        }}
      </button>
    </div>

    <p v-if="errorMessage" class="error-msg" role="alert">
      {{ errorMessage }}
    </p>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { auth } from '../firebase'

import {
  createUserWithEmailAndPassword,
  signInWithEmailAndPassword,
  EmailAuthProvider,
  reauthenticateWithCredential
} from 'firebase/auth'

const router = useRouter()
const props = defineProps({ reauthUser: { type: Object, default: null } })
const emit = defineEmits(['reauthenticated'])

const email = ref(props.reauthUser?.email || '')
const password = ref('')
const isSignUp = ref(false)
const isLoading = ref(false)
const errorMessage = ref('')

// ログイン・新規登録の切り替え
const toggleMode = () => {
  if (isLoading.value) return

  isSignUp.value = !isSignUp.value
  errorMessage.value = ''
}

// ログイン・新規アカウント登録
const handleSubmit = async () => {
  if (isLoading.value) return

  errorMessage.value = ''
  isLoading.value = true

  try {
    let res

    if (props.reauthUser) {
      try {
        if (auth.currentUser?.uid !== props.reauthUser.uid) throw new Error()
        const credential = EmailAuthProvider.credential(props.reauthUser.email, password.value)
        await reauthenticateWithCredential(props.reauthUser, credential)
        await props.reauthUser.getIdToken(true)
        if (auth.currentUser?.uid === props.reauthUser.uid) emit('reauthenticated')
      } finally {
        password.value = ''
        isLoading.value = false
      }
      return
    }

    if (isSignUp.value) {
      // 新規アカウント登録
      res = await createUserWithEmailAndPassword(
        auth,
        email.value.trim(),
        password.value
      )
    } else {
      // 既存アカウントでログイン
      res = await signInWithEmailAndPassword(
        auth,
        email.value.trim(),
        password.value
      )
    }

    // main側の認証確認処理を維持する。
    // IDトークンを変数やログに残さない。
    // 実行機能への認証情報は必要時に取得する。
    // 拡張機能には認証情報を渡さない。
    await res.user.getIdToken()

  } catch (err) {
    // Firebaseの生エラーには認証情報が
    // 含まれる可能性があるためログ出力しない。
    errorMessage.value =
      getJapaneseErrorMessage(err?.code)

    isLoading.value = false
    return
  }

  try {
    // 認証成功後、ルーター側で
    // プロジェクト登録状況を確認する。
    await router.replace('/')

  } catch {
    // 認証失敗と画面遷移失敗を区別する。
    errorMessage.value =
      '認証は完了しましたが、画面を移動できませんでした。' +
      '通信環境を確認して画面を再読み込みしてください。'

  } finally {
    password.value = ''
    isLoading.value = false
  }
}

// エラーメッセージの日本語化
const getJapaneseErrorMessage = (code) => {
  switch (code) {
    case 'auth/email-already-in-use':
      return 'このメールアドレスは既に登録されています。'

    case 'auth/invalid-email':
      return 'メールアドレスの形式が正しくありません。'

    case 'auth/weak-password':
      return 'パスワードは6文字以上で入力してください。'

    case 'auth/user-not-found':
    case 'auth/wrong-password':
    case 'auth/invalid-credential':
      return 'メールアドレスまたはパスワードが間違っています。'

    case 'auth/network-request-failed':
      return 'ネットワークに接続できません。通信環境を確認してください。'

    case 'auth/too-many-requests':
      return '操作回数が多すぎます。時間をおいて再度お試しください。'

    default:
      return '認証エラーが発生しました。'
  }
}
</script>

<style scoped>
.auth-container {
  width: min(100% - 32px, 400px);
  box-sizing: border-box;
  margin: 40px auto;
  padding: 32px;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  background-color: #ffffff;
  box-shadow: 0 18px 45px -28px rgba(15, 23, 42, 0.42),
              0 2px 8px rgba(15, 23, 42, 0.04);
}

h2 {
  text-align: center;
  color: #1e293b;
  margin: 0 0 28px;
  font-size: 26px;
  font-weight: 700;
}

.form-group {
  margin-bottom: 22px;
  display: flex;
  flex-direction: column;
}

label {
  font-size: 13px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 8px;
}

input {
  width: 100%;
  box-sizing: border-box;
  min-height: 46px;
  padding: 10px 13px;
  border: 1px solid #cbd5e1;
  border-radius: 7px;
  font-size: 14px;
  color: #1e293b;
  background: #fff;
}

input:focus-visible {
  outline: none;
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14);
}

.submit-btn {
  width: 100%;
  min-height: 46px;
  padding: 11px 16px;
  background-color: #2563eb;
  color: white;
  border: none;
  border-radius: 7px;
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
  margin-top: 2px;
}

.submit-btn:hover:not(:disabled) {
  background-color: #1d4ed8;
}

.submit-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.toggle-mode {
  text-align: center;
  margin-top: 20px;
  font-size: 13px;
}

.toggle-mode button {
  padding: 4px;
  border: 0;
  background: transparent;
  color: #2563eb;
  cursor: pointer;
  font: inherit;
}

.toggle-mode button:hover {
  color: #1d4ed8;
  text-decoration: underline;
}

.toggle-mode button:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.error-msg {
  color: #ef4444;
  font-size: 14px;
  margin-top: 12px;
  text-align: center;
}
</style>
