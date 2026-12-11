<template>
  <router-view v-slot="{ Component, route }">
    <component :is="Component" v-if="route.name !== 'Home' || uid" :key="route.name === 'Home' ? uid : undefined" />
  </router-view>
</template>

<script setup>
import { ref, onBeforeUnmount } from 'vue'
import { onAuthStateChanged } from 'firebase/auth'
import { auth } from './firebase'

// Homeのチャット、下書き、メンバー情報はFirebase利用者ごとの画面状態として扱う。
const uid = ref(auth.currentUser?.uid)
const unsubscribe = onAuthStateChanged(auth, user => { uid.value = user?.uid }, () => { uid.value = null })
onBeforeUnmount(unsubscribe)
</script>
