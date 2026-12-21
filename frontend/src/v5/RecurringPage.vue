<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { Check, Play, Plus, RefreshCw, SkipForward, Trash2 } from 'lucide-vue-next'
import { isPositive } from '../utils/decimal'
import { accountSelectOptions, type AccountList } from './accounts'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import { SHELL_KEY } from './shell'
import { activeByRoot } from './transactions'
import { useOperation } from './useOperation'

type Rule = {
  id: string
  name: string
  mode: 'auto' | 'confirm'
  tx_kind: 'expense' | 'income' | 'transfer'
  payload: { account: string; category?: string; to_account?: string; amount: string; currency: string; payee?: string; narration?: string }
  frequency: 'daily' | 'weekly' | 'monthly' | 'yearly'
  interval_val: number
  day_of_month: number | null
  start_date: string
  end_date: string | null
  next_run_date: string | null
  is_active: boolean
}

type RunItem = {
  id: string
  rule_id: string | null
  rule_name_snap: string
  scheduled_date: string
  status: 'pending_confirm' | 'executed' | 'skipped' | 'failed'
  transaction_id: string | null
  executed_at: string | null
}

const emit = defineEmits<{ lock: [locked: boolean] }>()
const shell = inject(SHELL_KEY, null)
const { phase, errorCode, reset, submit, check, checking } = useOperation()

const rules = ref<Rule[]>([])
const runs = ref<RunItem[]>([])
const accountList = ref<AccountList | null>(null)
const loading = ref(false)
const scanning = ref(false)
const notice = ref('')
const error = ref('')

// Pending confirmation amount overrides
const confirmOverrides = ref<Record<string, string>>({})
// Manual execute "as_scheduled" toggle
const asScheduled = ref(true)

// New rule form
const today = new Date()
const todayIso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
const showForm = ref(false)
const name = ref('')
const mode = ref<'auto' | 'confirm'>('confirm')
const txKind = ref<'expense' | 'income' | 'transfer'>('expense')
const frequency = ref<'daily' | 'weekly' | 'monthly' | 'yearly'>('monthly')
const dayOfMonth = ref<number | ''>(today.getDate())
const startDate = ref(todayIso)
const category = ref('')
const account = ref('')
const toAccount = ref('')
const amount = ref('')
const narration = ref('')
const savingRule = ref(false)

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
watch(locked, val => emit('lock', val), { flush: 'sync' })

const accounts = computed(() => accountList.value?.accounts ?? [])
const expenseAccounts = computed(() => activeByRoot(accounts.value, ['Expenses']))
const incomeAccounts = computed(() => activeByRoot(accounts.value, ['Income']))
const fundingAccounts = computed(() => activeByRoot(accounts.value, ['Assets', 'Liabilities']))
const categoryAccounts = computed(() => (txKind.value === 'income' ? incomeAccounts.value : expenseAccounts.value))
const fundingOptions = computed(() => accountSelectOptions(fundingAccounts.value))
const categoryOptions = computed(() => accountSelectOptions(categoryAccounts.value))
const toAccountOptions = computed(() => accountSelectOptions(fundingAccounts.value.filter(a => a.name !== account.value)))
const modeOptions: SelectOption[] = [
  { value: 'confirm', label: '待确认提醒', hint: '可改实付金额' },
  { value: 'auto', label: '自动入账', hint: '7天内补跑' },
]
const txKindOptions: SelectOption[] = [
  { value: 'expense', label: '支出' },
  { value: 'income', label: '收入' },
  { value: 'transfer', label: '转账' },
]
const frequencyOptions: SelectOption[] = [
  { value: 'monthly', label: '每月' },
  { value: 'weekly', label: '每周' },
  { value: 'daily', label: '每天' },
  { value: 'yearly', label: '每年' },
]
const pendingRuns = computed(() => runs.value.filter(r => r.status === 'pending_confirm'))
const historyRuns = computed(() => runs.value.filter(r => r.status !== 'pending_confirm'))
const canSaveRule = computed(() =>
  !savingRule.value &&
  !!name.value.trim() &&
  isPositive(amount.value) &&
  !!account.value &&
  (txKind.value === 'transfer' ? !!toAccount.value && toAccount.value !== account.value : !!category.value),
)

function reconcileDefaults() {
  const funds = fundingAccounts.value
  if (!funds.some(a => a.name === account.value)) account.value = funds[0]?.name ?? ''
  if (txKind.value === 'transfer') {
    if (!funds.some(a => a.name === toAccount.value) || toAccount.value === account.value) {
      toAccount.value = funds.find(a => a.name !== account.value)?.name ?? ''
    }
    return
  }
  const cats = categoryAccounts.value
  if (!cats.some(a => a.name === category.value)) category.value = cats[0]?.name ?? ''
}

watch([txKind, account], reconcileDefaults)

const freqLabels: Record<string, string> = { daily: '每天', weekly: '每周', monthly: '每月', yearly: '每年' }
const statusLabels: Record<string, string> = { executed: '已入账', skipped: '已跳过', failed: '失败', pending_confirm: '待确认' }

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [rRes, runRes, aRes] = await Promise.all([
      fetch('/api/v1/recurring/rules', { cache: 'no-store' }),
      fetch('/api/v1/recurring/runs', { cache: 'no-store' }),
      fetch('/api/v1/accounts', { cache: 'no-store' }),
    ])
    if (!rRes.ok || !runRes.ok) throw new Error()
    rules.value = (await rRes.json()).rules ?? []
    runs.value = (await runRes.json()).runs ?? []
    if (aRes.ok) {
      accountList.value = await aRes.json()
      reconcileDefaults()
    }
  } catch {
    error.value = '无法读取周期记账数据，请检查账本投影。'
  } finally {
    loading.value = false
  }
}

watch(phase, state => {
  if (state === 'completed') {
    notice.value = '已完成周期入账'
    error.value = ''
    reset()
    load()
    if (shell) shell.ledgerTick.value += 1
  } else if (state === 'failed') {
    error.value = `周期入账失败（${errorCode.value || '请检查账户与日期'}）`
  }
})

onMounted(load)

async function createRule() {
  if (!canSaveRule.value) return
  savingRule.value = true
  error.value = ''
  notice.value = ''
  try {
    const payload: Record<string, unknown> = {
      account: account.value,
      amount: amount.value.trim(),
      currency: accountList.value?.currency ?? 'CNY',
      narration: narration.value.trim(),
      ...(txKind.value === 'transfer' ? { to_account: toAccount.value } : { category: category.value }),
    }
    const res = await fetch('/api/v1/recurring/rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: name.value.trim(),
        mode: mode.value,
        tx_kind: txKind.value,
        frequency: frequency.value,
        day_of_month: frequency.value === 'monthly' && dayOfMonth.value !== '' ? Number(dayOfMonth.value) : null,
        start_date: startDate.value,
        payload,
      }),
    })
    if (!res.ok) throw new Error()
    showForm.value = false
    name.value = ''
    amount.value = ''
    narration.value = ''
    notice.value = '已创建周期规则'
    await load()
  } catch {
    error.value = '保存周期规则失败，请检查科目、日期与金额。'
  } finally {
    savingRule.value = false
  }
}

async function scanNow() {
  if (scanning.value || locked.value) return
  scanning.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await fetch('/api/v1/recurring/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    })
    if (!res.ok) throw new Error()
    const data = await res.json()
    notice.value = `扫描完成：自动入账 ${data.executed.length} 笔，待确认 ${data.pending_confirm.length} 笔`
    await load()
    if (data.executed.length && shell) shell.ledgerTick.value += 1
  } catch {
    error.value = '扫描到期规则失败。'
  } finally {
    scanning.value = false
  }
}

function executeNow(rule: Rule) {
  if (locked.value) return
  error.value = ''
  notice.value = ''
  submit(`/api/v1/recurring/rules/${encodeURIComponent(rule.id)}/execute`, {
    day: todayIso,
    as_scheduled: asScheduled.value,
  })
}

function confirmRun(run: RunItem) {
  if (locked.value) return
  error.value = ''
  notice.value = ''
  const override = confirmOverrides.value[run.id]?.trim()
  submit(`/api/v1/recurring/runs/${encodeURIComponent(run.id)}/confirm`, {
    day: todayIso,
    ...(override ? { amount_override: override } : {}),
  })
}

async function skipRun(run: RunItem) {
  const res = await fetch(`/api/v1/recurring/runs/${encodeURIComponent(run.id)}/skip`, { method: 'POST' })
  if (res.ok) {
    notice.value = '已跳过本期计划'
    await load()
  }
}

async function removeRule(rule: Rule) {
  const res = await fetch(`/api/v1/recurring/rules/${encodeURIComponent(rule.id)}`, { method: 'DELETE' })
  if (res.ok) {
    notice.value = '已删除周期规则（历史执行记录已保留）'
    await load()
  }
}
</script>

<template>
  <section class="rec-page">
    <header class="v5-toolbar">
      <p class="v5-subline">跨存储防重（bm_recurring_rule + bm_scheduled_date）· 月末自动钳位</p>
      <div class="head-actions">
        <button type="button" class="secondary-btn" :disabled="scanning || locked" @click="scanNow">
          <RefreshCw :size="15" />{{ scanning ? '扫描中…' : '立即扫描' }}
        </button>
        <button type="button" class="primary" @click="showForm = !showForm">
          <Plus :size="16" />新建规则
        </button>
      </div>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <aside v-if="error" class="warn-box" role="alert">{{ error }}</aside>
    <aside v-if="phase === 'unconfirmed'" class="warn-box" role="alert">
      <span>提交结果未确认，请勿重复提交。</span>
      <button type="button" :disabled="checking" @click="check">核对提交结果</button>
    </aside>

    <!-- Create rule form -->
    <form v-if="showForm" class="panel form-card" @submit.prevent="createRule">
      <h2>新建周期规则</h2>
      <div class="grid-2">
        <label class="field"><span>规则名称</span><input v-model="name" required maxlength="60" placeholder="如：房租 / 订阅" aria-label="规则名称" /></label>
        <div class="field"><span>执行模式</span>
          <AppleSelect v-model="mode" aria-label="执行模式" placeholder="选择执行模式" :options="modeOptions" :searchable="false" />
        </div>
        <div class="field"><span>交易类型</span>
          <AppleSelect v-model="txKind" aria-label="周期交易类型" placeholder="选择交易类型" :options="txKindOptions" :searchable="false" />
        </div>
        <label class="field"><span>金额</span><input v-model="amount" inputmode="decimal" placeholder="如 2000.00" aria-label="周期金额" required /></label>
        <div class="field"><span>{{ txKind === 'transfer' ? '转出账户' : txKind === 'income' ? '收款账户' : '付款账户' }}</span>
          <AppleSelect v-model="account" aria-label="周期资金账户" placeholder="选择账户" :options="fundingOptions" />
        </div>
        <div v-if="txKind !== 'transfer'" class="field"><span>{{ txKind === 'income' ? '收入分类' : '支出分类' }}</span>
          <AppleSelect v-model="category" aria-label="周期分类" placeholder="选择分类" :options="categoryOptions" />
        </div>
        <div v-else class="field"><span>转入账户</span>
          <AppleSelect v-model="toAccount" aria-label="周期转入账户" placeholder="选择转入账户" :options="toAccountOptions" />
        </div>
        <div class="field"><span>频率</span>
          <AppleSelect v-model="frequency" aria-label="周期频率" placeholder="选择频率" :options="frequencyOptions" :searchable="false" />
        </div>
        <label v-if="frequency === 'monthly'" class="field"><span>每月几日（1–31，月末自动钳位）</span>
          <input v-model="dayOfMonth" type="number" min="1" max="31" aria-label="每月执行日" />
        </label>
        <label class="field"><span>开始日期</span><input v-model="startDate" type="date" aria-label="开始日期" required /></label>
        <label class="field"><span>备注</span><input v-model="narration" maxlength="200" placeholder="选填" aria-label="周期备注" /></label>
      </div>
      <footer class="form-foot">
        <button type="button" @click="showForm = false">取消</button>
        <button type="submit" class="primary" :disabled="!canSaveRule">保存规则</button>
      </footer>
    </form>

    <!-- Pending confirmations -->
    <section v-if="pendingRuns.length" class="panel section-card" aria-label="待确认周期项">
      <h2>待确认提醒（{{ pendingRuns.length }}）</h2>
      <ul class="list">
        <li v-for="run in pendingRuns" :key="run.id" class="run-row">
          <div class="info">
            <strong>{{ run.rule_name_snap }}</strong>
            <small>计划日 {{ run.scheduled_date }}</small>
          </div>
          <div class="run-actions">
            <input
              v-model="confirmOverrides[run.id]"
              type="text"
              inputmode="decimal"
              placeholder="改实际金额（选填）"
              :aria-label="`实际金额 ${run.rule_name_snap}`"
              class="override-input"
            />
            <button type="button" class="primary" :disabled="locked" @click="confirmRun(run)"><Check :size="15" />确认入账</button>
            <button type="button" :disabled="locked" @click="skipRun(run)"><SkipForward :size="15" />跳过</button>
          </div>
        </li>
      </ul>
    </section>

    <!-- Rules list -->
    <section class="panel section-card">
      <header class="card-head">
        <h2>周期规则（{{ rules.length }}）</h2>
        <label class="check-label"><input v-model="asScheduled" type="checkbox" />手动执行作为本期计划（跳过原计划日）</label>
      </header>
      <p v-if="!rules.length" class="muted">还没有周期规则，点击「新建规则」添加房租、水电或订阅。</p>
      <ul v-else class="list">
        <li v-for="rule in rules" :key="rule.id" class="rule-row">
          <div class="info">
            <div class="title-line">
              <strong>{{ rule.name }}</strong>
              <span class="badge">{{ rule.mode === 'auto' ? '自动入账' : '待确认' }}</span>
              <span class="badge">{{ freqLabels[rule.frequency] }}</span>
            </div>
            <small>下次计划：{{ rule.next_run_date || '已结束' }}</small>
          </div>
          <div class="rule-right">
            <MoneyText :value="rule.payload.amount" :currency="rule.payload.currency" />
            <button type="button" :disabled="locked" :aria-label="'立即执行' + rule.name" @click="executeNow(rule)"><Play :size="14" />立即执行</button>
            <button type="button" class="del-btn" :aria-label="'删除规则' + rule.name" :disabled="locked" @click="removeRule(rule)"><Trash2 :size="15" /></button>
          </div>
        </li>
      </ul>
    </section>

    <!-- Execution history -->
    <section class="panel section-card">
      <h2>执行审计历史</h2>
      <p v-if="!historyRuns.length" class="muted">暂无历史执行记录。</p>
      <ul v-else class="list">
        <li v-for="run in historyRuns" :key="run.id" class="hist-row">
          <span>
            <strong>{{ run.rule_name_snap }}</strong>
            <small>计划日 {{ run.scheduled_date }}</small>
          </span>
          <span class="badge">{{ statusLabels[run.status] || run.status }}</span>
        </li>
      </ul>
    </section>
  </section>
</template>

<style scoped>
.rec-page { max-width:1140px; display:grid; gap:18px; }
.page-head, .head-actions, .card-head, .form-foot, .rule-right, .run-actions, .title-line { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
.title-line { justify-content:flex-start; }
.page-head h1 { margin:4px 0 0; }
.section-card, .form-card { display:grid; gap:14px; }
.section-card h2, .form-card h2 { margin:0; font-size:16px; }
.warn-box { padding:12px 14px; border-radius:var(--radius-md); background:var(--warn-soft); color:var(--warn); font-size:13px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.grid-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.grid-2 > * { min-width:0; }
.field { display:grid; gap:5px; font-size:13px; color:var(--muted); min-width:0; }
.field input, .field select, .override-input { min-height:40px; border:1px solid var(--line); background:var(--subtle); color:var(--ink); padding:6px 10px; border-radius:9px; font-size:14px; width:100%; min-width:0; max-width:100%; box-sizing:border-box; }
.field select { text-overflow:ellipsis; }
.override-input { width:160px; }
.list li { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; padding:10px 0; border-top:1px solid var(--line); }
.list li:first-child { border-top:none; }
.info small, .hist-row small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.rule-right :deep(.money) { font-size:15px; margin:0; }
.badge { padding:2px 8px; border-radius:999px; font-size:12px; background:var(--bg); border:1px solid var(--line); color:var(--muted); }
.check-label { display:flex; align-items:center; gap:6px; font-size:13px; color:var(--muted); }
.del-btn { color:var(--expense); min-width:36px; }
.muted { color:var(--muted); font-size:13px; margin:0; }
@media(max-width:767px) { .rec-page .v5-toolbar { align-items:stretch; } .head-actions { width:100%; } .head-actions > * { flex:1; } .grid-2 { grid-template-columns:1fr; } .field input, .field select { font-size:16px; min-height:44px; } .override-input { width:100%; font-size:16px; min-height:44px; } .run-actions { width:100%; } .run-actions > * { flex:1; min-height:44px; } }
</style>
