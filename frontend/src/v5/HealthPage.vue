<script setup lang="ts">
import { inject, onMounted, ref, watch } from 'vue'
import { Activity, CheckCircle2, RefreshCw, Search, ShieldAlert } from 'lucide-vue-next'
import { SHELL_KEY } from './shell'

type HealthReport = {
  ledger_valid: boolean
  ledger_error: string | null
  operating_currency: string | null
  projection_state: 'READY' | 'DIRTY'
  projection_version: number
  drift: number
  last_rebuilt_at: string | null
  files: string[]
  account_count: number
  transaction_count: number
  recent_operations: {
    operation_id: string
    op_type: string
    state: string
    result_id: string | null
    error_code: string | null
    updated_at: string
  }[]
}

const shell = inject(SHELL_KEY, null)
const appVersion = shell?.appVersion ?? ref('')
const health = ref<HealthReport | null>(null)
const loading = ref(false)
const busy = ref(false)
const notice = ref('')
const opQuery = ref('')
const opResult = ref<string>('')

async function loadHealth() {
  loading.value = true
  try {
    const res = await fetch('/api/v1/system/health', { cache: 'no-store' })
    if (res.ok) health.value = await res.json()
  } finally {
    loading.value = false
  }
}

async function checkDrift() {
  busy.value = true
  notice.value = ''
  try {
    const res = await fetch('/api/v1/system/projection/check', { cache: 'no-store' })
    const data = await res.json()
    notice.value = `一致性检查完成：状态 ${data.state}，漂移文件 ${data.drift} 个`
    await loadHealth()
  } finally {
    busy.value = false
  }
}

async function rebuildProjection() {
  busy.value = true
  notice.value = ''
  try {
    const res = await fetch('/api/v1/system/projection/rebuild', { method: 'POST' })
    if (!res.ok) {
      notice.value = '重建投影失败，请检查账本语法错误。'
    } else {
      notice.value = '投影重建完成，已恢复 READY 状态。'
      if (shell) shell.ledgerTick.value += 1
    }
    await loadHealth()
  } finally {
    busy.value = false
  }
}

async function lookupOperation() {
  if (!opQuery.value.trim()) return
  opResult.value = ''
  const res = await fetch(`/api/v1/system/operations/${encodeURIComponent(opQuery.value.trim())}`, { cache: 'no-store' })
  if (!res.ok) {
    opResult.value = '未找到该 operation_id 记录（404）'
    return
  }
  const d = await res.json()
  opResult.value = `类型 ${d.op_type} · 状态 ${d.state}${d.result_id ? ' · 结果 ' + d.result_id : ''}`
}

if (shell) watch(shell.ledgerTick, loadHealth)
onMounted(loadHealth)
</script>

<template>
  <section class="health-page">
    <header class="v5-toolbar">
      <p class="v5-subline">BeanMind<template v-if="appVersion"> v{{ appVersion }}</template> · bean-check 体检 · 四合一投影运维 · DIRTY 态仍可用</p>
      <div class="ops-bar">
        <button type="button" class="secondary-btn" :disabled="busy" @click="loadHealth"><Activity :size="15" />刷新状态</button>
        <button type="button" class="secondary-btn" :disabled="busy" @click="checkDrift">检查一致性</button>
        <button type="button" class="primary" :disabled="busy" @click="rebuildProjection"><RefreshCw :size="15" />重建投影</button>
      </div>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <p v-if="loading && !health" class="muted">正在体检…</p>

    <template v-else-if="health">
      <div class="kpis">
        <article class="panel stat-card">
          <p>Beancount 语法校验</p>
          <strong class="status-val" :class="health.ledger_valid ? 'ok' : 'bad'">
            <component :is="health.ledger_valid ? CheckCircle2 : ShieldAlert" :size="20" />
            {{ health.ledger_valid ? '通过 (0 错误)' : '校验失败' }}
          </strong>
          <small v-if="health.ledger_error">{{ health.ledger_error }}</small>
        </article>
        <article class="panel stat-card">
          <p>SQLite 投影状态</p>
          <strong class="status-val" :class="health.projection_state === 'READY' ? 'ok' : 'bad'">
            {{ health.projection_state }} · v{{ health.projection_version }}
          </strong>
          <small>漂移文件：{{ health.drift }}</small>
        </article>
        <article class="panel stat-card">
          <p>账本规模</p>
          <strong class="status-val">{{ health.transaction_count }} 笔交易</strong>
          <small>{{ health.account_count }} 个账户 · 主币种 {{ health.operating_currency || '—' }}</small>
        </article>
        <article class="panel stat-card">
          <p>显式分片清单</p>
          <strong class="status-val">{{ health.files.length }} 个文件</strong>
          <small>100% 显式 include</small>
        </article>
      </div>

      <section class="panel card-block">
        <h2>写操作幂等核对（operation_id）</h2>
        <form class="lookup-form" @submit.prevent="lookupOperation">
          <input v-model="opQuery" placeholder="输入 UUID 核对是否已落盘…" aria-label="查询操作编号" />
          <button type="submit"><Search :size="15" />核对</button>
        </form>
        <p v-if="opResult" class="eyebrow" role="status">{{ opResult }}</p>
      </section>

      <div class="two-cols">
        <section class="panel card-block">
          <h2>显式分片文件列表</h2>
          <ul class="mono-list">
            <li v-for="f in health.files" :key="f">{{ f }}</li>
          </ul>
        </section>

        <section class="panel card-block">
          <h2>最近写操作日志</h2>
          <p v-if="!health.recent_operations.length" class="muted">暂无写操作记录。</p>
          <ul v-else class="op-list">
            <li v-for="op in health.recent_operations.slice(0, 10)" :key="op.operation_id">
              <div>
                <strong>{{ op.op_type }}</strong>
                <small>{{ op.operation_id.slice(0, 8) }}… · {{ op.updated_at.slice(0, 19).replace('T', ' ') }}</small>
              </div>
              <span class="badge" :class="op.state === 'COMPLETED' ? 'ok-badge' : 'warn-badge'">{{ op.state }}</span>
            </li>
          </ul>
        </section>
      </div>
    </template>
  </section>
</template>

<style scoped>
.health-page { display: grid; gap: 18px; }
.ops-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.stat-card { display: grid; gap: 8px; min-height: 112px; }
.status-val { display: flex; align-items: center; gap: 6px; font-size: 19px; color: var(--ink); }
.status-val.ok { color: var(--income); }.status-val.bad { color: var(--expense); }.stat-card small { margin-left:0; font-size:12px; color:var(--muted); }
.card-block { display: grid; gap: 14px; align-content: start; }.card-block h2 { margin:0; font-size:16px; }
.lookup-form { display:flex; gap:8px; flex-wrap:wrap; }.lookup-form input { flex:1; min-width:200px; min-height:40px; border:1px solid var(--line); background:var(--subtle); color:var(--ink); padding:6px 10px; border-radius:var(--radius-md); font-size:14px; }
.two-cols { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:18px; }.mono-list li { font:13px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace; padding:6px 0; border-top:1px solid var(--line); color:var(--muted); }.mono-list li:first-child { border-top:none; }
.op-list li { display:flex; justify-content:space-between; align-items:center; gap:8px; padding:10px 0; border-top:1px solid var(--line); }.op-list li:first-child { border-top:none; }.op-list small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.badge { padding:3px 9px; border-radius:999px; font-size:11px; font-weight:600; }.ok-badge { background:var(--soft); color:var(--accent); }.warn-badge { background:var(--warn-soft); color:var(--warn); }.muted { color:var(--muted); font-size:13px; margin:0; }
@media(max-width:767px) {
  .health-page .v5-toolbar { align-items:stretch; }.ops-bar { width:100%; }.ops-bar > * { flex:1; }.two-cols { grid-template-columns:1fr; }
  .stat-card { padding:14px; gap:6px; min-height:0; }.stat-card p { font-size:12px; margin:0; }
  .status-val { font-size:16px; line-height:1.35; gap:5px; }.status-val svg { width:18px; height:18px; flex:none; }
  .ops-bar > * { min-height:44px; }
  .lookup-form input { min-width:0; flex:1 1 100%; font-size:16px; min-height:44px; }
  .lookup-form button { flex:1 1 100%; min-height:44px; }
  .mono-list li { overflow-wrap:anywhere; }
}
</style>
