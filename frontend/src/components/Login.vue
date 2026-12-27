
<template>
  <div class="auth-container">
    <h2>{{ isSignUp ? '新規アカウント登録' : 'ログイン' }}</h2>

    <form @submit.prevent="handleSubmit" class="auth-form">
      <div v-if="isSignUp" class="form-group">
        <label for="auth-name">名前</label>
        <input id="auth-name" v-model="name" required autocomplete="name"
          placeholder="1〜50文字" :disabled="isLoading" />
      </div>
      <div class="form-group">
        <label for="auth-email">メールアドレス</label>
        <input
          id="auth-email"
          :disabled="!!createdUid || isLoading"
          type="email"
          v-model="email"
          required
          autocomplete="email"
          placeholder="example@test.com"
        />
      </div>

      <div v-if="!createdUid" class="form-group">
        <label for="auth-password">パスワード</label>
        <input
          id="auth-password"
          type="password"
          v-model="password"
          required
          :autocomplete="isSignUp ? 'new-password' : 'current-password'"
          placeholder="6文字以上"
        />
      </div>

      <button type="submit" class="submit-btn" :disabled="isLoading">
        {{
          isLoading
            ? '処理中...'
            : isSignUp
              ? (createdUid ? '名前の保存を再試行' : '新規登録')
              : 'ログイン'
        }}
      </button>
    </form>

    <button v-if="createdUid" :disabled="isLoading" @click="router.replace('/')">
      名前を後で設定して続ける
    </button>
    <div v-else class="toggle-mode">
      <button
        type="button"
        @click="isSignUp = !isSignUp"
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
import { validateName, saveName } from '../services/taskApi'

import {
  createUserWithEmailAndPassword,
  signInWithEmailAndPassword
} from 'firebase/auth'

const router = useRouter()

const email = ref('')
const name = ref('')
const createdUid = ref('')
const password = ref('')
const isSignUp = ref(false)
const isLoading = ref(false)
const errorMessage = ref('')

const handleSubmit = async () => {
  if (isLoading.value) return

  errorMessage.value = ''
  isLoading.value = true

  try {
    if (isSignUp.value) {
      try {
        validateName(name.value)
      } catch (error) {
        errorMessage.value = error.message
        return
      }
      if (!createdUid.value) {
        const { user } = await createUserWithEmailAndPassword(auth, email.value, password.value)
        createdUid.value = user.uid
        password.value = ''
      }
      try {
        await saveName(name.value, createdUid.value)
      } catch (error) {
        errorMessage.value = 'アカウントは作成済みです。名前の保存を確認できません。' + error.message
        return
      }
    } else {
      // ログイン
      await signInWithEmailAndPassword(
        auth,
        email.value,
        password.value
      )
    }

    // 認証成功後、ルーターがプロジェクト登録状況を確認する
    await router.replace('/')
  } catch (err) {
    console.error(err)
    errorMessage.value = getJapaneseErrorMessage(err.code)
  } finally {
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
