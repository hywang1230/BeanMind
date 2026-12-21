<script setup lang="ts">
import { ref, watch } from 'vue'
import { X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import MoneyText from './MoneyText.vue'

type LedgerEntry = {
  transaction_id: string
  tx_date: string
  flag: string
  payee: string | null
  narration: string
  account: string
  amount: string
  currency: string
  running_balance: string
}

type AccountLedger = {
  account: string
  alias: string
  root_type: string
  first: string
  last: string
  operating_currency: string
  opening_balances: Record<string, string>
  period_debits: Record<string, string>
  period_credits: Record<string, string>
  closing_balances: Record<string, string>
  entries: LedgerEntry[]
}

const props = defineProps<{
  account: string | null
  first: string
  last: string
}>()
const emit = defineEmits<{ close: [] }>()

const data = ref<AccountLedger | null>(null)
const loading = ref(false)
const error = ref(false)

async function load() {
  if (!props.account) return
  loading.value = true
  error.value = false
  try {
    const params = new URLSearchParams({ account: props.account, first: props.first, last: props.last })
    const res = await fetch(`/api/v1/reports/account-ledger?${params.toString()}`, { cache: 'no-store' })
    if (!res.ok) throw new Error()
    data.value = await res.json()
  } catch {
    error.value = true
  } finally {
    loading.value = false
  }
}

watch(() => [props.account, props.first, props.last], () => {
  if (props.account) load()
  else data.value = null
}, { immediate: true })
</script>

<template>
  <DialogRoot :open="!!account" @update:open="val => { if (!val) emit('close') }">
    <DialogOverlay class="v5-shade" />
    <DialogContent class="v5-ledger-drawer">
      <header class="drawer-head">
        <DialogTitle>科目区间明细 · {{ data?.alias || account }}</DialogTitle>
        <button type="button" aria-label="关闭科目明细" @click="emit('close')"><X :size="20" /></button>
      </header>
      <DialogDescription class="desc">{{ account }} · {{ first }} 至 {{ last }}</DialogDescription>

      <p v-if="loading" class="muted">正在加载科目明细…</p>
      <aside v-else-if="error" class="panel" role="alert">无法读取科目明细。</aside>
      <template v-else-if="data">
        <section class="summary-grid">
          <div class="stat-box">
            <small>期初余额</small>
            <MoneyText v-for="(v, c) in data.opening_balances" :key="'o' + c" :value="v" :currency="c" />
            <span v-if="!Object.keys(data.opening_balances).length" class="muted">0</span>
          </div>
          <div class="stat-box">
            <small>期间借方</small>
            <MoneyText v-for="(v, c) in data.period_debits" :key="'d' + c" :value="v" :currency="c" />
            <span v-if="!Object.keys(data.period_debits).length" class="muted">0</span>
          </div>
          <div class="stat-box">
            <small>期间贷方</small>
            <MoneyText v-for="(v, c) in data.period_credits" :key="'c' + c" :value="v" :currency="c" />
            <span v-if="!Object.keys(data.period_credits).length" class="muted">0</span>
          </div>
          <div class="stat-box">
            <small>期末余额</small>
            <MoneyText v-for="(v, c) in data.closing_balances" :key="'e' + c" :value="v" :currency="c" />
            <span v-if="!Object.keys(data.closing_balances).length" class="muted">0</span>
          </div>
        </section>

        <p v-if="!data.entries.length" class="muted">该区间内无发生额。</p>
        <ul v-else class="entry-list">
          <li v-for="(e, idx) in data.entries" :key="e.transaction_id + idx">
            <div class="entry-main">
              <strong>{{ e.payee || e.narration || '无备注' }}</strong>
              <small>{{ e.tx_date }} · {{ e.account }}</small>
            </div>
            <div class="entry-nums">
              <MoneyText :value="e.amount" :currency="e.currency" />
              <small>余额 <MoneyText :value="e.running_balance" :currency="e.currency" /></small>
            </div>
          </li>
        </ul>
      </template>
    </DialogContent>
  </DialogRoot>
</template>

<style scoped>
.v5-shade, .v5-ledger-drawer { position:fixed; inset:0; z-index:30; }
.v5-shade { background:rgb(8 16 24 / 38%); }
.v5-ledger-drawer {
  left:auto; width:480px; max-width:100vw; background:var(--surface); color:var(--ink);
  overflow-y:auto; padding:18px 22px 24px; border-left:1px solid var(--line); display:grid; gap:14px; align-content:start;
}
.drawer-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.drawer-head h2 { margin:0; font-size:18px; }
.desc, .muted { font-size:13px; color:var(--muted); margin:0; }
.summary-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
.stat-box { padding:10px 12px; border-radius:10px; background:var(--bg); border:1px solid var(--line); }
.stat-box small { display:block; font-size:12px; color:var(--muted); margin-left:0; }
.stat-box :deep(.money) { font-size:14px; margin:2px 0 0; }
.entry-list { border:1px solid var(--line); border-radius:12px; overflow:hidden; }
.entry-list li { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:10px 12px; border-top:1px solid var(--line); }
.entry-list li:first-child { border-top:none; }
.entry-main small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.entry-nums { text-align:right; white-space:nowrap; }
.entry-nums :deep(.money) { font-size:14px; margin:0; }
.entry-nums small { display:block; font-size:12px; color:var(--muted); }
.entry-nums small :deep(.money) { display:inline; font-size:12px; color:inherit; }
@media(max-width:767px) {
  .v5-ledger-drawer { top:auto; width:100%; max-height:92dvh; border-left:none; border-radius:20px 20px 0 0; padding:14px 16px max(18px,env(safe-area-inset-bottom)); }
}
</style>
