<template>
  <aside class="chat-panel">
    <section class="chat-shell">
      <header class="chat-header">
        <div><strong>{{ copy.title }}</strong><small>{{ members.length }}{{ copy.memberCount }}</small></div>
        <label>
          <span>PROJECT</span>
          <select :value="projectId || ''" @change="$emit('project-change', Number($event.target.value))" :disabled="!projects.length">
            <option v-if="!projects.length" value="">{{ copy.noProjects }}</option>
            <option v-for="project in projects" :key="project.id" :value="project.id">{{ project.name }}</option>
          </select>
        </label>
      </header>

      <div ref="messageList" class="messages" aria-live="polite">
        <button v-if="hasOlder" class="older-button" type="button" :disabled="loadingOlder" @click="loadOlder">{{ loadingOlder ? copy.loading : copy.older }}</button>
        <p v-if="!teamId || !projectId" class="empty">{{ copy.selectProject }}</p>
        <p v-else-if="!messages.length && !loading" class="empty">{{ copy.empty }}</p>
        <article v-for="item in messages" :key="item.id" class="message-row" :class="{ mine: item.user_id === currentUserId }">
          <div class="message-bubble">
            <strong>{{ item.user_id === currentUserId ? (currentUserName || item.sender_name || copy.me) : (item.sender_name || copy.member) }}</strong>
            <p>{{ item.message }}</p>
            <time :datetime="isoTime(item.created_at)">{{ formatTime(item.created_at) }}</time>
          </div>
        </article>
        <p v-if="loading" class="status">{{ copy.loading }}</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </div>

      <form class="composer" @submit.prevent="sendMessage">
        <textarea v-model="draft" rows="2" maxlength="2000" :disabled="!projectId || sending" :placeholder="copy.placeholder" @keydown="onKeydown"></textarea>
        <button type="submit" :disabled="!projectId || sending || !draft.trim()">{{ sending ? copy.sending : copy.send }}</button>
      </form>
    </section>
  </aside>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { auth } from '../firebase';

const props = defineProps({
  teamId: { type: Number, default: null },
  projectId: { type: Number, default: null },
  projects: { type: Array, default: () => [] },
  members: { type: Array, default: () => [] }
});
defineEmits(['project-change']);

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';
const copy = { title: "\u30d7\u30ed\u30b8\u30a7\u30af\u30c8\u30c1\u30e3\u30c3\u30c8", memberCount: "\u4eba\u306e\u30e1\u30f3\u30d0\u30fc", noProjects: "\u30d7\u30ed\u30b8\u30a7\u30af\u30c8\u304c\u3042\u308a\u307e\u305b\u3093", loading: "\u8aad\u307f\u8fbc\u307f\u4e2d\u2026", older: "\u904e\u53bb\u306e\u30e1\u30c3\u30bb\u30fc\u30b8\u3092\u8aad\u307f\u8fbc\u3080", selectProject: "\u30c1\u30e3\u30c3\u30c8\u3059\u308b\u30d7\u30ed\u30b8\u30a7\u30af\u30c8\u3092\u9078\u629e\u3057\u3066\u304f\u3060\u3055\u3044\u3002", empty: "\u6700\u521d\u306e\u30e1\u30c3\u30bb\u30fc\u30b8\u3092\u9001\u3063\u3066\u307f\u307e\u3057\u3087\u3046\u3002", me: "\u81ea\u5206", member: "\u30e1\u30f3\u30d0\u30fc", placeholder: "\u30e1\u30c3\u30bb\u30fc\u30b8\u3092\u5165\u529b\u2026", send: "\u9001\u4fe1", sending: "\u9001\u4fe1\u4e2d\u2026", login: "\u30ed\u30b0\u30a4\u30f3\u72b6\u614b\u3092\u78ba\u8a8d\u3067\u304d\u307e\u305b\u3093\u3002\u518d\u30ed\u30b0\u30a4\u30f3\u3057\u3066\u304f\u3060\u3055\u3044\u3002", token: "\u8a8d\u8a3c\u60c5\u5831\u3092\u53d6\u5f97\u3067\u304d\u307e\u305b\u3093\u3002\u518d\u30ed\u30b0\u30a4\u30f3\u3057\u3066\u304f\u3060\u3055\u3044\u3002", network: "\u30c1\u30e3\u30c3\u30c8\u901a\u4fe1\u306b\u5931\u6557\u3057\u307e\u3057\u305f\u3002\u6642\u9593\u3092\u304a\u3044\u3066\u518d\u5ea6\u304a\u8a66\u3057\u304f\u3060\u3055\u3044\u3002", unauthorized: "\u8a8d\u8a3c\u304c\u5207\u308c\u307e\u3057\u305f\u3002\u518d\u30ed\u30b0\u30a4\u30f3\u3057\u3066\u304f\u3060\u3055\u3044\u3002", forbidden: "\u3053\u306e\u30d7\u30ed\u30b8\u30a7\u30af\u30c8\u306e\u30c1\u30e3\u30c3\u30c8\u306f\u95b2\u89a7\u3067\u304d\u307e\u305b\u3093\u3002", notFound: "\u30d7\u30ed\u30b8\u30a7\u30af\u30c8\u304c\u898b\u3064\u304b\u308a\u307e\u305b\u3093\u3002", olderError: "\u904e\u53bb\u30e1\u30c3\u30bb\u30fc\u30b8\u3092\u53d6\u5f97\u3067\u304d\u307e\u305b\u3093\u3002", sendError: "\u30e1\u30c3\u30bb\u30fc\u30b8\u3092\u9001\u4fe1\u3067\u304d\u307e\u305b\u3093\u3002", tooLong: "\u30e1\u30c3\u30bb\u30fc\u30b8\u306f2000\u6587\u5b57\u4ee5\u5185\u3067\u5165\u529b\u3057\u3066\u304f\u3060\u3055\u3044\u3002" };
const currentUserId = ref(null);
const currentUserName = ref('');
const messages = ref([]);
const draft = ref('');
const loading = ref(false);
const loadingOlder = ref(false);
const hasOlder = ref(false);
const sending = ref(false);
const error = ref('');
const messageList = ref(null);
let pollTimer = null;
let requestVersion = 0;
const lastId = computed(() => messages.value.at(-1)?.id || 0);

async function apiRequest(teamId, projectId, options = {}) {
  const user = auth.currentUser;
  if (!user) throw new Error(copy.login);
  let token;
  try { token = await user.getIdToken(); }
  catch { throw new Error(copy.token); }
  let response;
  try {
    response = await fetch(`${apiBase}/api/teams/${teamId}/projects/${projectId}/messages${options.query || ''}`, {
      method: options.method || 'GET',
      headers: { Authorization: `Bearer ${token}`, ...(options.body ? { 'Content-Type': 'application/json' } : {}) },
      body: options.body
    });
  } catch { throw new Error(copy.network); }
  if (!response.ok) {
    if (response.status === 401) throw new Error(copy.unauthorized);
    if (response.status === 403) throw new Error(copy.forbidden);
    if (response.status === 404) throw new Error(copy.notFound);
    throw new Error(copy.network);
  }
  return response.json();
}

function scrollToLatest() {
  requestAnimationFrame(() => { if (messageList.value) messageList.value.scrollTop = messageList.value.scrollHeight; });
}

async function loadMessages(version, initial = false) {
  if (!props.teamId || !props.projectId) return;
  try {
    const result = await apiRequest(props.teamId, props.projectId, {
      query: initial || !lastId.value ? '?limit=50' : `?after_id=${lastId.value}&limit=100`
    });
    if (version !== requestVersion) return;
    const known = new Set(messages.value.map((item) => item.id));
    const additions = result.filter((item) => !known.has(item.id));
    if (initial) {
      messages.value = result;
      hasOlder.value = result.length === 50;
    }
    else if (additions.length) messages.value = [...messages.value, ...additions];
    if (additions.length || initial) scrollToLatest();
    error.value = '';
  } catch (err) {
    if (version === requestVersion) error.value = err instanceof Error ? err.message : copy.network;
  } finally {
    if (version === requestVersion) loading.value = false;
  }
}

function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

function startChat() {
  stopPolling();
  const version = ++requestVersion;
  messages.value = [];
  hasOlder.value = false;
  draft.value = '';
  error.value = '';
  if (!props.teamId || !props.projectId) return;
  loading.value = true;
  loadMessages(version, true);
  pollTimer = setInterval(() => loadMessages(version), 3000);
}

async function loadOlder() {
  if (loadingOlder.value || !hasOlder.value || !props.teamId || !props.projectId) return;
  const version = requestVersion;
  const firstId = messages.value[0]?.id;
  const previousHeight = messageList.value?.scrollHeight || 0;
  loadingOlder.value = true;
  try {
    const result = await apiRequest(props.teamId, props.projectId, { query: `?before_id=${firstId}&limit=50` });
    if (version !== requestVersion) return;
    messages.value = [...result, ...messages.value];
    hasOlder.value = result.length === 50;
    requestAnimationFrame(() => {
      if (messageList.value) messageList.value.scrollTop += messageList.value.scrollHeight - previousHeight;
    });
  } catch (err) {
    error.value = err instanceof Error ? err.message : copy.olderError;
  } finally {
    loadingOlder.value = false;
  }
}

watch(() => [props.teamId, props.projectId], startChat, { immediate: true });
watch(() => props.members, (items) => {
  const user = auth.currentUser;
  const currentEmail = user?.email?.toLocaleLowerCase();
  const currentMember = items.find((item) => item.email?.toLocaleLowerCase() === currentEmail);
  currentUserId.value = currentMember?.user_id ?? null;
  currentUserName.value = currentMember?.name || user?.displayName || user?.email?.split('@')[0] || '';
}, { immediate: true, deep: true });

function onKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    sendMessage();
  }
}

async function sendMessage() {
  const message = draft.value.trim();
  if (!message || sending.value || !props.teamId || !props.projectId) return;
  if (message.length > 2000) { error.value = copy.tooLong; return; }
  sending.value = true;
  error.value = '';
  try {
    const sent = await apiRequest(props.teamId, props.projectId, { method: 'POST', body: JSON.stringify({ message }) });
    if (props.projectId !== sent.project_id) return;
    if (!messages.value.some((item) => item.id === sent.id)) messages.value = [...messages.value, sent];
    draft.value = '';
    scrollToLatest();
  } catch (err) {
    error.value = err instanceof Error ? err.message : copy.sendError;
  } finally {
    sending.value = false;
  }
}

function formatTime(value) {
  return new Intl.DateTimeFormat('ja-JP', { timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit' }).format(new Date(isoTime(value)));
}

function isoTime(value) {
  return typeof value === 'string' && !/(Z|[+-]\d{2}:\d{2})$/.test(value) ? `${value}Z` : value;
}

onBeforeUnmount(() => { stopPolling(); requestVersion += 1; });
</script>

<style scoped>
* { box-sizing: border-box; }
.chat-panel { flex: 0 1 360px; width: 360px; min-width: 270px; height: 100%; min-height: 0; padding: 16px; background: #e2e8f0; overflow: hidden; }
.chat-shell { height: 100%; max-width: 400px; margin: auto; min-height: 0; padding: 18px; border-radius: 12px; background: #17677d; display: flex; flex-direction: column; gap: 12px; }
.chat-header { flex-shrink: 0; display: flex; flex-direction: column; gap: 10px; color: white; }
.chat-header > div { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.chat-header small { color: #dbeafe; font-size: 12px; }
.chat-header label { min-width: 0; padding: 8px 10px; border-radius: 7px; background: white; color: #64748b; display: flex; flex-direction: column; gap: 3px; font-size: 10px; }
.chat-header select { width: 100%; min-width: 0; border: 0; background: white; color: #172033; font-size: 15px; font-weight: 700; }
.messages { flex: 1; min-height: 0; overflow-y: auto; padding: 12px 8px; border-radius: 9px; background: #f8fafc; display: flex; flex-direction: column; gap: 10px; }
.message-row { display: flex; justify-content: flex-start; }
.message-row.mine { justify-content: flex-end; }
.message-bubble { max-width: 85%; padding: 8px 11px; border-radius: 12px 12px 12px 3px; background: white; color: #172033; box-shadow: 0 1px 3px #0f172a18; overflow-wrap: anywhere; }
.mine .message-bubble { border-radius: 12px 12px 3px 12px; background: #dbeafe; }
.message-bubble strong { display: block; margin-bottom: 3px; color: #334155; font-size: 11px; }
.message-bubble p { margin: 0; white-space: pre-wrap; font-size: 14px; line-height: 1.5; }
.message-bubble time { display: block; margin-top: 4px; color: #64748b; text-align: right; font-size: 10px; }
.empty, .status { margin: auto; color: #64748b; text-align: center; font-size: 13px; }
.older-button { flex-shrink: 0; align-self: center; border: 0; border-radius: 5px; padding: 6px 9px; background: #e2e8f0; color: #334155; font-size: 11px; }
.error { flex-shrink: 0; margin: 0; padding: 7px 9px; border-radius: 6px; background: #fee2e2; color: #991b1b; font-size: 12px; overflow-wrap: anywhere; }
.composer { flex-shrink: 0; display: flex; align-items: stretch; gap: 8px; }
.composer textarea { flex: 1; min-width: 0; resize: vertical; min-height: 44px; max-height: 130px; padding: 9px; border: 0; border-radius: 7px; font: inherit; font-size: 14px; }
.composer button { flex-shrink: 0; padding: 0 13px; border: 0; border-radius: 7px; background: #bfdbfe; color: #172033; font-weight: 700; }
.composer button:disabled { opacity: .55; cursor: not-allowed; }
@media (max-width: 1100px) { .chat-panel { flex-basis: 300px; width: 300px; padding: 10px; } .chat-shell { padding: 12px; } }
@media (max-width: 760px) { .chat-panel { flex: 0 0 100%; width: 100%; height: min(70vh, 620px); padding: 8px; } .chat-shell { max-width: none; } }
</style>
