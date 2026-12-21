<script setup lang="ts">
import { ref } from 'vue'
import { registerSW } from 'virtual:pwa-register'
import { locked } from './router'

const needRefresh = ref(false)
const updating = ref(false)
const updateError = ref('')

const updateServiceWorker = registerSW({
  onNeedRefresh() {
    needRefresh.value = true
    updateError.value = ''
  },
})

async function applyUpdate() {
  if (locked.value || updating.value) return
  updating.value = true
  updateError.value = ''
  try {
    await updateServiceWorker(true)
  } catch {
    updateError.value = '更新失败，请稍后重试。'
    updating.value = false
  }
}
</script>

<template>
  <aside v-if="needRefresh" class="pwa-bar panel" role="status" aria-live="polite">
    <div>
      <strong>发现新版本</strong>
      <small>{{ updateError || '静态资源已就绪，点击立即刷新应用（不会缓存财务 API）。' }}</small>
    </div>
    <div class="pwa-actions">
      <button type="button" :disabled="updating" @click="needRefresh = false">稍后</button>
      <button type="button" class="primary" :disabled="updating || locked" @click="applyUpdate">
        {{ updating ? '更新中…' : '立即更新' }}
      </button>
    </div>
  </aside>
</template>

<style scoped>
.pwa-bar {
  position:fixed; right:16px; bottom:74px; left:16px; z-index:40; max-width:500px; margin:0 auto;
  display:flex; align-items:center; justify-content:space-between; gap:12px; padding:14px 16px;
  border-radius:16px; box-shadow:0 10px 34px rgb(29 29 31 / 15%);
}
.pwa-bar small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.pwa-actions { display:flex; gap:8px; flex:none; }
@media(max-width:767px) { .pwa-bar { bottom:82px; flex-direction:column; align-items:stretch; } .pwa-actions { justify-content:flex-end; } }
</style>
