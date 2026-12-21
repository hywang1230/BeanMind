<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { CheckCircle2, Plus, Scale } from 'lucide-vue-next'
import { isValidAmount, isZero } from '../utils/decimal'
import { accountSelectOptions, type Account, type AccountList } from './accounts'
import AppleSelect from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import { SHELL_KEY } from './shell'
import { activeByRoot } from './transactions'
import { useOperation } from './useOperation'

type LedgerRow = {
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

const emit = defineEmits<{ lock: [locked: boolean] }>()
const shell = inject(SHELL_KEY, null)
const { phase, errorCode, reset, submit, check, checking } = useOperation()

const tomorrowIso = () => {
  const d = new Date()
  d.setDate(d.getDate() + 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

const accounts = ref<Account[]>([])
const operatingCurrency = ref('CNY')
const selectedAccount = ref('')
const filterFlag = ref<'all' | '!'>('all')
const assertDate = ref(tomorrowIso())
const targetBalance = ref('')
const entries = ref<LedgerRow[]>([])
const preview = ref<{
  book_balance: string
  actual_balance: string | null
  diff: string | null
  last_assertion: { assert_date: string; amount_dec: string } | null
} | null>(null)
const notice = ref('')
const loadError = ref(false)

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
watch(locked, val => emit('lock', val), { flush: 'sync' })

const reconcilableAccounts = computed(() => activeByRoot(accounts.value, ['Assets', 'Liabilities']))
const accountOptions = computed(() => accountSelectOptions(reconcilableAccounts.value))
const activeAccountObj = computed(() => reconcilableAccounts.value.find(a => a.name === selectedAccount.value))
const activeCurrency = computed(() => {
  const acc = activeAccountObj.value
  if (!acc) return operatingCurrency.value
  return acc.currencies[0] || Object.keys(acc.balances)[0] || operatingCurrency.value
})
const visibleEntries = computed(() =>
  filterFlag.value === '!' ? entries.value.filter(e => e.flag === '!') : entries.value,
)
const isBalanced = computed(() => !!preview.value && preview.value.diff !== null && isZero(preview.value.diff))

async function loadAccounts() {
  try {
    const res = await fetch('/api/v1/accounts', { cache: 'no-store' })
    if (!res.ok) throw new Error()
    const data: AccountList = await res.json()
    accounts.value = data.accounts
    operatingCurrency.value = data.currency
    if (!selectedAccount.value && reconcilableAccounts.value.length) {
      selectedAccount.value = reconcilableAccounts.value[0]!.name
    }
  } catch {
    loadError.value = true
  }
}

async function loadWorkbench() {
  if (!selectedAccount.value) return
  loadError.value = false
  try {
    const params = new URLSearchParams({ assert_date: assertDate.value, currency: activeCurrency.value })
    if (targetBalance.value.trim() && isValidAmount(targetBalance.value.trim())) {
      params.set('actual_balance', targetBalance.value.trim())
    }
    const prevRes = await fetch(
      `/api/v1/accounts/${encodeURIComponent(selectedAccount.value)}/reconcile-preview?${params.toString()}`,
      { cache: 'no-store' },
    )
    if (!prevRes.ok) throw new Error()
    preview.value = await prevRes.json()
    if (!targetBalance.value && preview.value) targetBalance.value = preview.value.book_balance

    const startDay = preview.value?.last_assertion?.assert_date ?? '2000-01-01'
    const ledParams = new URLSearchParams({
      account: selectedAccount.value,
      first: startDay,
      last: assertDate.value,
    })
    const ledRes = await fetch(`/api/v1/reports/account-ledger?${ledParams.toString()}`, { cache: 'no-store' })
    if (ledRes.ok) {
      const ledData = await ledRes.json()
      entries.value = ledData.entries ?? []
    }
  } catch {
    loadError.value = true
  }
}

watch(selectedAccount, () => {
  targetBalance.value = ''
  loadWorkbench()
})
watch([assertDate, targetBalance], () => { if (selectedAccount.value) loadWorkbench() })
if (shell) watch(shell.ledgerTick, loadWorkbench)

watch(phase, state => {
  if (state === 'completed') {
    notice.value = '已更新逐笔核对状态'
    reset()
    loadWorkbench()
    if (shell) shell.ledgerTick.value += 1
  }
})

onMounted(async () => {
  await loadAccounts()
  await loadWorkbench()
})

function toggleFlag(row: LedgerRow) {
  if (locked.value) return
  notice.value = ''
  const nextFlag = row.flag === '*' ? '!' : '*'
  submit(`/api/v1/transactions/${encodeURIComponent(row.transaction_id)}/flag`, { flag: nextFlag }, { method: 'PATCH' })
}

function finalizeReconcile() {
  if (!selectedAccount.value || locked.value || !isBalanced.value) return
  notice.value = ''
  submit(`/api/v1/accounts/${encodeURIComponent(selectedAccount.value)}/reconcile`, {
    assert_date: assertDate.value,
    currency: activeCurrency.value,
    actual_balance: targetBalance.value.trim(),
    strategy: 'assert_only',
  })
}
</script>

<template>
  <section class="wb-page">
    <header class="v5-toolbar">
      <p class="v5-subline">逐笔核对工作台 · 实时运行余额与 balance 断言</p>
      <div class="head-controls">
        <div class="account-picker">
          <AppleSelect v-model="selectedAccount" aria-label="对账账户" placeholder="选择对账账户" :options="accountOptions" />
        </div>
        <div class="seg-tabs" role="tablist">
          <button type="button" role="tab" :class="{ active: filterFlag === 'all' }" @click="filterFlag = 'all'">全部</button>
          <button type="button" role="tab" :class="{ active: filterFlag === '!' }" @click="filterFlag = '!'">仅未核对 (!)</button>
        </div>
      </div>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <aside v-if="loadError" class="panel" role="alert">无法加载对账工作台，请检查账本投影。</aside>

    <div v-else class="split-layout">
      <!-- Left: chronological transactions with per-row flag checkbox & running balance -->
      <section class="panel left-pane" aria-label="对账流水列表">
        <header class="pane-head">
          <h2>{{ activeAccountObj?.alias || '账户' }} · 期间流水（{{ visibleEntries.length }}）</h2>
          <small v-if="preview?.last_assertion">上次核对：{{ preview.last_assertion.assert_date }}</small>
        </header>
        <p v-if="!visibleEntries.length" class="muted">该筛选条件下暂无流水。</p>
        <ul v-else class="wb-list">
          <li v-for="(row, idx) in visibleEntries" :key="row.transaction_id + idx">
            <label class="flag-check">
              <input
                type="checkbox"
                :checked="row.flag === '*'"
                :disabled="locked"
                :aria-label="'核对 ' + (row.payee || row.narration || row.transaction_id)"
                @change="toggleFlag(row)"
              />
              <span class="tx-info">
                <strong>{{ row.payee || row.narration || '无备注' }}</strong>
                <small>{{ row.tx_date }} · {{ row.flag === '*' ? '已核对 (*)' : '待核对 (!)' }}</small>
              </span>
            </label>
            <div class="tx-nums">
              <MoneyText :value="row.amount" :currency="row.currency" />
              <small>余额 <MoneyText :value="row.running_balance" :currency="row.currency" /></small>
            </div>
          </li>
        </ul>
      </section>

      <!-- Right: target vs book balance summary & 1-click balance commit -->
      <aside class="panel right-pane" aria-label="对账目标面板">
        <h2><Scale :size="18" />余额核对</h2>
        <label class="field">
          <span>断言日期（含前一日交易）</span>
          <input v-model="assertDate" type="date" aria-label="工作台断言日期" />
        </label>
        <label class="field">
          <span>目标实际余额 ({{ activeCurrency }})</span>
          <input v-model="targetBalance" type="text" inputmode="decimal" aria-label="目标实际余额" />
        </label>

        <div v-if="preview" class="summary-rows">
          <div><span>当前账面余额</span><MoneyText :value="preview.book_balance" :currency="activeCurrency" /></div>
          <div><span>目标实际余额</span><MoneyText :value="preview.actual_balance" :currency="activeCurrency" /></div>
          <div class="diff-row" :class="{ ok: isBalanced }">
            <span>剩余差额</span>
            <MoneyText :value="preview.diff" :currency="activeCurrency" />
          </div>
        </div>

        <aside v-if="phase === 'failed'" class="warn-box" role="alert">操作未成功（{{ errorCode }}）。</aside>
        <aside v-if="phase === 'unconfirmed'" class="warn-box" role="alert">
          <span>提交结果未确认，请勿重复提交。</span>
          <button type="button" :disabled="checking" @click="check">核对提交结果</button>
        </aside>

        <button type="button" class="primary" :disabled="locked || !isBalanced" @click="finalizeReconcile">
          <CheckCircle2 :size="16" />完成对账（写入 balance）
        </button>
        <button v-if="shell" type="button" class="secondary-btn" @click="shell.openComposer(null)">
          <Plus :size="15" />补记一笔遗漏流水
        </button>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.wb-page { max-width:1200px; min-width:0; display:grid; gap:18px; }
.page-head, .head-controls, .pane-head { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; min-width:0; }
.page-head h1 { margin:4px 0 0; }
.head-controls .account-picker { width:min(320px, 100%); min-width:0; }
.tabs { display:flex; gap:4px; background:var(--surface); padding:4px; border:1px solid var(--line); border-radius:10px; }
.tabs button { min-height:34px; padding:0 10px; border-radius:8px; color:var(--muted); font-size:13px; }
.tabs button.active { background:var(--soft); color:var(--accent); }
.split-layout { display:grid; grid-template-columns:minmax(0,1.6fr) minmax(280px,1fr); gap:18px; align-items:start; }
.left-pane, .right-pane { display:grid; gap:12px; min-width:0; }
.left-pane h2, .right-pane h2 { margin:0; font-size:16px; display:flex; align-items:center; gap:6px; }
.wb-list li { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:13px 0; border-top:1px solid var(--line); }
.wb-list li:first-child { border-top:none; }
.flag-check { display:flex; align-items:center; gap:10px; cursor:pointer; min-width:0; }
.flag-check input { width:18px; height:18px; flex:none; }
.tx-info small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.tx-nums { text-align:right; white-space:nowrap; }
.tx-nums :deep(.money) { font-size:14px; margin:0; }
.tx-nums small { display:block; font-size:12px; color:var(--muted); }
.tx-nums small :deep(.money) { display:inline; font-size:12px; color:inherit; }
.field { display:grid; gap:5px; font-size:13px; color:var(--muted); }
.field input { min-height:38px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 10px; border-radius:9px; font-size:14px; width:100%; }
.summary-rows { display:grid; gap:8px; padding:14px; background:var(--subtle); border-radius:var(--radius-md); border:1px solid var(--line); }
.summary-rows > div { display:flex; justify-content:space-between; align-items:center; font-size:13px; color:var(--muted); }
.summary-rows :deep(.money) { font-size:14px; margin:0; }
.diff-row.ok { color:var(--accent); font-weight:700; }
.secondary-btn { border:1px solid var(--line); background:var(--surface); color:var(--ink); }
.warn-box { padding:10px 12px; border-radius:var(--radius-md); background:var(--warn-soft); color:var(--warn); font-size:13px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.muted { color:var(--muted); font-size:13px; margin:0; }
@media(max-width:960px) { .split-layout { grid-template-columns:1fr; } }
@media(max-width:767px) { .wb-page .v5-toolbar { align-items:stretch; } .head-controls { width:100%; } .head-controls .account-picker { flex:1 1 100%; width:100%; } .head-controls .seg-tabs { width:100%; } .head-controls .seg-tabs button { flex:1; } .right-pane { position:static; order:-1; } .field input { font-size:16px; min-height:44px; } }
</style>
