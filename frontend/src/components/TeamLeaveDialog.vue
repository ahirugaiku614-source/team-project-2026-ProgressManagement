<template>
  <dialog ref="dialog" aria-labelledby="team-leave-title" @cancel.prevent="cancel">
    <h2 id="team-leave-title">チームから脱退する</h2>
    <p v-if="loading" role="status">所属状況を確認しています…</p>
    <form v-else-if="preview" @submit.prevent="submit">
      <p v-if="preview.is_last">
        「{{ preview.team_name }}」の最後のメンバーです。脱退すると、チームと招待コード、
        プロジェクト、タスク、チャット・DM、提出・レビュー履歴、管理Git、Editorの保存ファイルが削除されます。
        この操作は取り消せません。
      </p>
      <p v-else>
        「{{ preview.team_name }}」から脱退しますか？ 担当タスクは未割当になり、
        このチームのチャットやEditorにアクセスできなくなります。
      </p>
      <label v-if="preview.is_owner && !preview.is_last">
        引き継ぐオーナー
        <select v-model="successorId" required :disabled="busy || !!submitted">
          <option disabled :value="null">後任を選択してください</option>
          <option v-for="member in preview.successors" :key="member.user_id" :value="member.user_id">
            {{ member.name }}（ID {{ member.user_id }}）
          </option>
        </select>
      </label>
      <p v-if="preview.is_owner && !preview.is_last">
        引継ぎにより、後任のこのチームでの作業基準が失効します。先に作業を保存し、引継ぎ後にEditorを開き直すよう後任に伝えてください。
      </p>
      <label v-if="preview.is_last">
        <input v-model="confirmed" type="checkbox" :disabled="busy || !!submitted" />
        「{{ preview.team_name }}」と関連データの削除に同意します
      </label>
      <div class="actions">
        <button type="button" autofocus :disabled="busy" @click="cancel">閉じる</button>
        <button type="submit" class="leave" :disabled="!canSubmit">
          {{ busy ? '処理中…' : submitted ? '同じ操作の結果を確認' : preview.is_last ? 'チームを削除して脱退' : '脱退する' }}
        </button>
      </div>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <button v-if="!preview && !loading" type="button" @click="cancel">閉じる</button>
  </dialog>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'

const props = defineProps({ teamId: { type: Number, required: true }, request: { type: Function, required: true } })
const emit = defineEmits(['close', 'left'])
const dialog = ref(null), preview = ref(null), successorId = ref(null)
const confirmed = ref(false), loading = ref(false), busy = ref(false), error = ref('')
const submitted = ref(null)
const base = `/api/teams/${props.teamId}`
const canSubmit = computed(() => {
  const team = preview.value
  if (!team || busy.value || loading.value) return false
  if (team.is_last) return confirmed.value
  return !team.is_owner || team.successors.some(member => member.user_id === successorId.value)
})

async function refresh() {
  preview.value = null
  confirmed.value = false
  submitted.value = null
  successorId.value = null
  loading.value = true
  try {
    const team = await props.request(base + '/leave-preview', { cache: 'no-store' })
    if (team?.team_id !== props.teamId || typeof team.is_last !== 'boolean' ||
        typeof team.is_owner !== 'boolean' || !Array.isArray(team.successors)) throw new Error()
    preview.value = team
    if (team.is_owner && !team.is_last && team.successors.length === 1) successorId.value = team.successors[0].user_id
  } catch {
    error.value = '所属状況を確認できません。画面を閉じてチーム情報を確認してください。'
  } finally {
    loading.value = false
  }
}

onMounted(() => { dialog.value.showModal(); refresh() })

function cancel() { if (!busy.value) emit('close') }

async function submit() {
  if (!canSubmit.value) return
  busy.value = true
  error.value = ''
  try {
    // 応答喪失時は、確認済みの操作IDと引継ぎ先をそのまま再使用する。
    submitted.value ??= {
      operation_id: crypto.randomUUID(),
      confirm_delete: preview.value.is_last && confirmed.value,
      successor_id: preview.value.is_owner && !preview.value.is_last ? successorId.value : null,
    }
    const result = await props.request(base + '/leave', { method: 'POST', body: JSON.stringify(submitted.value) })
    if (result?.team_id !== props.teamId || typeof result.deletion_pending !== 'boolean') throw new Error()
    emit('left', result)
  } catch (err) {
    if (err?.status === 409) {
      error.value = 'チームの状態が変わりました。現在の内容を確認して、もう一度選択してください。'
      await refresh()
    } else if (err?.status === 403 || err?.status === 404) {
      preview.value = null
      error.value = 'このチームから脱退できません。所属状況を確認してください。'
    } else {
      error.value = '脱退結果を確認できません。同じ操作の結果を確認してください。'
    }
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
dialog { width: min(30rem, 90vw); box-sizing: border-box; padding: 1.5rem; border: 1px solid #cbd5e1;
  border-radius: 12px; color: #1e293b; font: inherit; }
dialog::backdrop { background: rgb(15 23 42 / 45%); }
h2 { margin: 0; font-size: 1.25rem; }
p { line-height: 1.6; }
label { display: block; margin: 1rem 0; }
select { display: block; max-width: 100%; margin-top: .4rem; padding: .5rem; font: inherit; }
.actions { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: .5rem; margin-top: 1.25rem; }
button { padding: .5rem .9rem; border: 0; border-radius: 6px; font: inherit; cursor: pointer; }
.leave { background: #9f2525; color: white; }
button:disabled { opacity: .55; cursor: default; }
[role="alert"] { color: #9f2525; }
</style>
