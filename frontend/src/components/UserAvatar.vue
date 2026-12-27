<script setup>
import { ref, watch } from 'vue'
import { readAvatar, revisions } from '../services/avatars'

const props = defineProps({ id: Number })
const src = ref('')
function clearImage() {
  URL.revokeObjectURL(src.value)
  src.value = ''
}
watch(() => [props.id, revisions.get(props.id)], async ([id], _, cleanup) => {
  let active = true
  src.value = ''
  cleanup(() => {
    active = false
    URL.revokeObjectURL(src.value)
  })
  if (!id) return
  const image = await readAvatar(id).catch(() => null)
  if (active && image) src.value = URL.createObjectURL(image.blob)
}, { immediate: true })
</script>

<template>
  <img v-if="src" :src="src" alt="" @error="clearImage" />
  <slot v-else />
</template>

<style scoped>
img { width: 100%; height: 100%; contain: size; border-radius: 50%; object-fit: cover; min-width: 0; min-height: 0; }
</style>
