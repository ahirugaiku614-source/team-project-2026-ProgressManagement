<template>
  <router-view v-slot="{ Component }">
    <component v-if="Component" :is="Component" />
    <p v-else role="status">ログイン状態とプロジェクト情報を確認しています…</p>
  </router-view>
</template>

<script setup>
</script>
