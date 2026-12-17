<script setup>
import { computed, ref, watch } from 'vue'
import { acceptedExtensions } from '../code-sharing/localFiles.mjs'
const props = defineProps({ state: { type: Object, required: true }, model: { type: Object, required: true } })
const selected = ref([]), removed = ref([])
const disabled = computed(() => props.state.busy || !props.model.localReady())
watch(() => props.state.localFiles?.id, () => { selected.value = []; removed.value = [] })
function download(path) {
  const content = props.model.localContent(path)
  if (typeof content !== 'string') return
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([content], { type: 'application/octet-stream' }))
  a.download = path.split('/').at(-1)
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 30000)
}
function choose(event) {
  props.model.resetLocalPreview()
  const paths = props.state.localFiles.paths
  selected.value = Array.from(event.target.files, file => {
    const matches = paths.filter(path => path.split('/').at(-1) === file.name)
    return { file, path: matches.length === 1 ? matches[0] : matches.length ? '' : file.name }
  })
  event.target.value = ''
}
</script>

<template>
  <details class="local">
    <summary>パソコンで編集したファイルを取り込む</summary>
    <p>担当ファイルをダウンロードし、VS CodeなどでUTF-8のまま保存してください。</p>
    <button type="button" :disabled="disabled" @click="model.exportLocal">担当ファイルを取得</button>
    <template v-if="state.localFiles">
      <fieldset :disabled="disabled">
        <legend>担当フォルダー</legend>
        <div v-for="path in state.localFiles.paths" :key="path" class="row">
          <button type="button" @click="download(path)">{{ path }} を保存</button>
          <label><input v-model="removed" type="checkbox" :value="path" @change="model.resetLocalPreview">削除する</label>
        </div>
      </fieldset>
      <p>取り込むのはUTF-8のテキスト本文だけです。リンク、アーカイブ、バイナリ、秘密情報は対象外です。</p>
      <p>ブラウザーでは元のリンクを判別できません。通常ファイルを直接選んでください。選ばなかったファイルは削除されません。</p>
      <label>変更ファイルを選択 <input type="file" multiple :accept="acceptedExtensions" :disabled="disabled" @change="choose"></label>
      <label v-for="(entry, i) in selected" :key="i" class="row">{{ entry.file.name }} の取込先
        <input v-model="entry.path" type="text" :disabled="disabled" placeholder="担当フォルダー内の相対パス"
               @input="model.resetLocalPreview">
      </label>
      <button type="button" :disabled="disabled || (!selected.length && !removed.length) || selected.some(f => !f.path)"
              @click="model.previewLocal(selected, removed)">取り込む差分を確認</button>
      <section v-if="state.localPreview" aria-label="取込前の差分">
        <div v-for="row in state.localPreview" :key="row.path">
          <strong>{{ ({A:'追加', M:'更新', D:'削除'})[row.change] }}　{{ row.path }}</strong>
          <pre>{{ row.patch }}</pre>
        </div>
        <p>元の環境を保持して新しい環境を作ります。取り込んだ後、下の手順で正式収集・提出してください。</p>
        <button type="button" :disabled="disabled" @click="model.importLocal">確認した変更を新しい環境に取り込む</button>
      </section>
    </template>
    <button type="button" :disabled="state.busy" @click="model.checkEnvironment">準備結果を確認</button>
  </details>
</template>

<style scoped>
.local { margin: .8rem 0; overflow-wrap: anywhere; }
summary { font-weight: 600; cursor: pointer; }
fieldset { min-width: 0; max-height: 18rem; overflow: auto; margin-block: .8rem; }
.row { display: flex; align-items: center; flex-wrap: wrap; gap: .6rem; margin-block: .4rem; }
button { margin: .25rem 0; padding: .5rem; cursor: pointer; }
button:disabled { cursor: not-allowed; }
input[type=text] { flex: 1; min-width: 10rem; padding: .5rem; }
pre { white-space: pre-wrap; overflow: auto; max-height: 18rem; }
</style>
