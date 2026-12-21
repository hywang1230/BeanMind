<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { CheckCircle2, Plus, Receipt, X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { isPositive } from '../utils/decimal'
import { accountSelectOptions, type AccountList } from './accounts'
import AppleSelect from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import { SHELL_KEY } from './shell'
import { activeByRoot } from './transactions'
import { useOperation } from './useOperation'

type SettlementItem = {
  transaction_id: string
  tx_date: string
  payee: string | null
  narration: string
  recovered_amount: string
  absorbed_amount: string
  currency: string
}

type ReimbItem = {
  link: string
  advance_tx_id: string
  tx_date: string
  payee: string | null
  narration: string
  receivable_account: string
  receivable_alias: string
  currency: string
  original_amount: string
  recovered_amount: string
  absorbed_amount: string
  remaining_amount: string
  status: 'open' | 'partial' | 'settled'
  settlements: SettlementItem[]
}

const emit = defineEmits<{ lock: [locked: boolean] }>()
const shell = inject(SHELL_KEY, null)
const { phase, errorCode, reset, submit, check, checking } = useOperation()

const items = ref<ReimbItem[]>([])
const openTotals = ref<Record<string, string>>({})
const accountList = ref<AccountList | null>(null)
const statusFilter = ref<'all' | 'open' | 'partial' | 'settled'>('all')
const loadError = ref(false)
const notice = ref('')

// Advance drawer
const showAdvance = ref(false)
const today = new Date()
const todayIso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
const advDay = ref(todayIso)
const advReceivable = ref('')
const advFunding = ref('')
const advAmount = ref('')
const advSelfAmount = ref('')
const advSelfCategory = ref('')
const advPayee = ref('')
const advNarration = ref('')

// Settle drawer
const settling = ref<ReimbItem | null>(null)
const settleDay = ref(todayIso)
const settleRecvAccount = ref('')
const settleRecAmount = ref('')
const settleAbsAccount = ref('')
const settleAbsAmount = ref('')
const settleNarration = ref('')

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
watch(locked, val => emit('lock', val), { flush: 'sync' })

const accounts = computed(() => accountList.value?.accounts ?? [])
const receivableAccounts = computed(() => {
  const preferred = accounts.value.filter(
    a =>
      a.active &&
      a.name.startsWith('Assets:') &&
      (a.name.startsWith('Assets:Receivables:') || a.kind === 'receivable' || /应收|报销/.test(a.name) || /应收|报销/.test(a.alias)),
  )
  if (preferred.length) return preferred
  return accounts.value.filter(a => a.active && a.name.startsWith('Assets:'))
})
const fundingAccounts = computed(() =>
  activeByRoot(accounts.value, ['Assets', 'Liabilities']).filter(a => !a.name.startsWith('Assets:Receivables:')),
)
const expenseAccounts = computed(() => activeByRoot(accounts.value, ['Expenses']))
const receivableOptions = computed(() => accountSelectOptions(receivableAccounts.value))
const fundingOptions = computed(() => accountSelectOptions(fundingAccounts.value))
const expenseOptions = computed(() => accountSelectOptions(expenseAccounts.value))

const filteredItems = computed(() =>
  statusFilter.value === 'all' ? items.value : items.value.filter(i => i.status === statusFilter.value),
)
const statusLabel: Record<string, string> = { open: '待收回', partial: '部分收回', settled: '已结清' }

async function load() {
  loadError.value = false
  try {
    const [rRes, aRes] = await Promise.all([
      fetch('/api/v1/reimbursements', { cache: 'no-store' }),
      fetch('/api/v1/accounts', { cache: 'no-store' }),
    ])
    if (!rRes.ok) throw new Error()
    const rData = await rRes.json()
    items.value = rData.items ?? []
    openTotals.value = rData.open_totals ?? {}
    if (aRes.ok) {
      accountList.value = await aRes.json()
      if (!advReceivable.value && receivableAccounts.value.length) advReceivable.value = receivableAccounts.value[0]!.name
      if (!advFunding.value && fundingAccounts.value.length) advFunding.value = fundingAccounts.value[0]!.name
      if (!advSelfCategory.value && expenseAccounts.value.length) advSelfCategory.value = expenseAccounts.value[0]!.name
    }
  } catch {
    loadError.value = true
  }
}

watch(phase, state => {
  if (state === 'completed') {
    notice.value = settling.value ? '已完成报销核销' : '已记录垫付待报销'
    showAdvance.value = false
    settling.value = null
    reset()
    load()
    if (shell) shell.ledgerTick.value += 1
  }
})

if (shell) watch(shell.ledgerTick, load)
onMounted(load)

function openAdvance() {
  if (locked.value) return
  reset()
  advDay.value = todayIso
  advAmount.value = ''
  advSelfAmount.value = ''
  advPayee.value = ''
  advNarration.value = ''
  if (!advReceivable.value && receivableAccounts.value.length) advReceivable.value = receivableAccounts.value[0]!.name
  if (!advFunding.value && fundingAccounts.value.length) advFunding.value = fundingAccounts.value[0]!.name
  showAdvance.value = true
}

function openSettle(item: ReimbItem) {
  if (locked.value) return
  reset()
  settling.value = item
  settleDay.value = todayIso
  settleRecvAccount.value = fundingAccounts.value[0]?.name ?? ''
  settleRecAmount.value = item.remaining_amount
  settleAbsAccount.value = expenseAccounts.value[0]?.name ?? ''
  settleAbsAmount.value = ''
  settleNarration.value = ''
}

function submitAdvance() {
  if (locked.value || !advReceivable.value || !advFunding.value || !isPositive(advAmount.value)) return
  submit('/api/v1/reimbursements/advance', {
    day: advDay.value,
    receivable_account: advReceivable.value,
    funding_account: advFunding.value,
    reimbursable_amount: advAmount.value.trim(),
    currency: accountList.value?.currency ?? 'CNY',
    ...(isPositive(advSelfAmount.value) ? { self_amount: advSelfAmount.value.trim(), self_category: advSelfCategory.value } : {}),
    ...(advPayee.value.trim() ? { payee: advPayee.value.trim() } : {}),
    narration: advNarration.value.trim(),
  })
}

function submitSettle() {
  const s = settling.value
  if (!s || locked.value) return
  const hasRec = isPositive(settleRecAmount.value)
  const hasAbs = isPositive(settleAbsAmount.value)
  if (!hasRec && !hasAbs) return
  submit('/api/v1/reimbursements/settle', {
    link: s.link,
    day: settleDay.value,
    ...(hasRec ? { received_account: settleRecvAccount.value, recovered_amount: settleRecAmount.value.trim() } : {}),
    ...(hasAbs ? { expense_account: settleAbsAccount.value, absorbed_amount: settleAbsAmount.value.trim() } : {}),
    narration: settleNarration.value.trim(),
  })
}
</script>

<template>
  <section class="reimb-page">
    <header class="v5-toolbar">
      <p class="v5-subline">关联交易动态推导 · 支持分次部分回款与转个人支出，不回改历史文件</p>
      <button type="button" class="primary" :disabled="locked" @click="openAdvance"><Plus :size="16" />记录垫付 / AA</button>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <aside v-if="loadError" class="panel" role="alert">
      暂时无法读取报销数据，请检查账本投影。
      <button type="button" @click="load">重试</button>
    </aside>

    <template v-else>
      <section class="panel summary-bar">
        <div>
          <small>当前待收总额</small>
          <div class="totals-row">
            <MoneyText v-for="(v, c) in openTotals" :key="c" :value="v" :currency="c" />
            <span v-if="!Object.keys(openTotals).length" class="money">CNY 0.00</span>
          </div>
        </div>
        <div class="seg-tabs" role="tablist">
          <button type="button" role="tab" :class="{ active: statusFilter === 'all' }" @click="statusFilter = 'all'">全部 ({{ items.length }})</button>
          <button type="button" role="tab" :class="{ active: statusFilter === 'open' }" @click="statusFilter = 'open'">待收回</button>
          <button type="button" role="tab" :class="{ active: statusFilter === 'partial' }" @click="statusFilter = 'partial'">部分收回</button>
          <button type="button" role="tab" :class="{ active: statusFilter === 'settled' }" @click="statusFilter = 'settled'">已结清</button>
        </div>
      </section>

      <p v-if="!filteredItems.length" class="panel muted">当前没有符合筛选条件的报销/垫付记录。</p>

      <div v-else class="cards-grid">
        <article v-for="item in filteredItems" :key="item.link" class="panel reimb-card">
          <header class="card-head">
            <div>
              <strong>{{ item.payee || item.narration || '垫付待报销' }}</strong>
              <small>{{ item.tx_date }} · {{ item.receivable_alias }} · ^{{ item.link }}</small>
            </div>
            <span class="status-badge" :class="item.status">{{ statusLabel[item.status] }}</span>
          </header>

          <div class="nums-4">
            <div><small>原始垫付</small><MoneyText :value="item.original_amount" :currency="item.currency" /></div>
            <div><small>已收回</small><MoneyText :value="item.recovered_amount" :currency="item.currency" /></div>
            <div><small>已转个人</small><MoneyText :value="item.absorbed_amount" :currency="item.currency" /></div>
            <div><small>剩余待收</small><MoneyText :value="item.remaining_amount" :currency="item.currency" /></div>
          </div>

          <ul v-if="item.settlements.length" class="settle-log">
            <li v-for="st in item.settlements" :key="st.transaction_id">
              <span>{{ st.tx_date }} · {{ st.narration }}</span>
              <span class="st-amts">
                <span v-if="isPositive(st.recovered_amount)">收回 <MoneyText :value="st.recovered_amount" :currency="st.currency" /></span>
                <span v-if="isPositive(st.absorbed_amount)">自付 <MoneyText :value="st.absorbed_amount" :currency="st.currency" /></span>
              </span>
            </li>
          </ul>

          <footer v-if="item.status !== 'settled'" class="card-foot">
            <button type="button" class="primary" :aria-label="'核销' + (item.payee || item.narration)" @click="openSettle(item)">
              <CheckCircle2 :size="15" />核销 / 收款
            </button>
          </footer>
        </article>
      </div>
    </template>

    <!-- Advance / AA Drawer -->
    <DialogRoot :open="showAdvance" @update:open="val => { if (!val && !locked) showAdvance = false }">
      <DialogOverlay class="v5-shade" />
      <DialogContent class="v5-reimb-drawer">
        <header class="drawer-head">
          <DialogTitle><Receipt :size="18" />记录垫付 / AA</DialogTitle>
          <button type="button" aria-label="关闭垫付表单" :disabled="locked" @click="showAdvance = false"><X :size="20" /></button>
        </header>
        <DialogDescription class="muted">挂账至 Assets:Receivables:* 并生成唯一 ^reimb-* 追踪链接。</DialogDescription>
        <aside v-if="!receivableAccounts.length" class="warn-box">
          尚未创建应收账户（Assets:Receivables:*），请先在「账户与资产」中新增应收子账户。
        </aside>
        <form v-else class="form-grid" @submit.prevent="submitAdvance">
          <fieldset :disabled="locked" class="reimb-fieldset">
            <div class="form-grid">
              <div class="row-2">
                <label class="field"><span>垫付日期</span><input v-model="advDay" type="date" aria-label="垫付日期" required /></label>
                <label class="field"><span>待报销金额</span><input v-model="advAmount" inputmode="decimal" placeholder="1000.00" aria-label="待报销金额" required /></label>
              </div>
              <div class="row-2">
                <div class="field"><span>应收科目</span>
                  <AppleSelect v-model="advReceivable" aria-label="应收科目" placeholder="选择应收科目" :options="receivableOptions" :disabled="locked" />
                </div>
                <div class="field"><span>付款账户</span>
                  <AppleSelect v-model="advFunding" aria-label="垫付付款账户" placeholder="选择付款账户" :options="fundingOptions" :disabled="locked" />
                </div>
              </div>
              <div class="row-2">
                <label class="field"><span>AA 自付金额（选填）</span><input v-model="advSelfAmount" inputmode="decimal" placeholder="留空表示全额垫付" aria-label="自付金额" /></label>
                <div class="field"><span>AA 自付分类</span>
                  <AppleSelect v-model="advSelfCategory" aria-label="自付分类" placeholder="选择分类" :options="expenseOptions" :disabled="locked" />
                </div>
              </div>
              <div class="row-2">
                <label class="field"><span>商户</span><input v-model="advPayee" maxlength="200" aria-label="垫付商户" /></label>
                <label class="field"><span>说明</span><input v-model="advNarration" maxlength="500" aria-label="垫付说明" /></label>
              </div>
            </div>
          </fieldset>
          <aside v-if="phase === 'failed'" class="warn-box" role="alert">提交失败（{{ errorCode }}）。</aside>
          <aside v-if="phase === 'unconfirmed'" class="warn-box" role="alert">
            <span>提交结果未确认，请勿重复提交。</span>
            <button type="button" :disabled="checking" @click="check">核对提交结果</button>
          </aside>
          <button type="submit" class="primary" :disabled="locked || !isPositive(advAmount)">保存垫付记录</button>
        </form>
      </DialogContent>
    </DialogRoot>

    <!-- Settle Drawer -->
    <DialogRoot :open="!!settling" @update:open="val => { if (!val && !locked) settling = null }">
      <DialogOverlay class="v5-shade" />
      <DialogContent v-if="settling" class="v5-reimb-drawer">
        <header class="drawer-head">
          <DialogTitle>核销报销 · {{ settling.payee || settling.narration }}</DialogTitle>
          <button type="button" aria-label="关闭核销表单" :disabled="locked" @click="settling = null"><X :size="20" /></button>
        </header>
        <DialogDescription class="muted">剩余待收：{{ settling.currency }} {{ settling.remaining_amount }}（支持分次部分回款或转个人承担）</DialogDescription>
        <form class="form-grid" @submit.prevent="submitSettle">
          <fieldset :disabled="locked" class="reimb-fieldset">
            <div class="form-grid">
              <label class="field"><span>核销日期</span><input v-model="settleDay" type="date" aria-label="核销日期" required /></label>
              <div class="row-2">
                <label class="field"><span>本次回款金额（可部分）</span><input v-model="settleRecAmount" inputmode="decimal" placeholder="0.00" aria-label="回款金额" /></label>
                <div class="field"><span>收款账户</span>
                  <AppleSelect v-model="settleRecvAccount" aria-label="核销收款账户" placeholder="选择收款账户" :options="fundingOptions" :disabled="locked" />
                </div>
              </div>
              <div class="row-2">
                <label class="field"><span>转个人承担金额（选填）</span><input v-model="settleAbsAmount" inputmode="decimal" placeholder="0.00" aria-label="转个人金额" /></label>
                <div class="field"><span>个人支出科目</span>
                  <AppleSelect v-model="settleAbsAccount" aria-label="个人支出科目" placeholder="选择支出科目" :options="expenseOptions" :disabled="locked" />
                </div>
              </div>
              <label class="field"><span>核销说明</span><input v-model="settleNarration" maxlength="500" placeholder="如：首笔报销到账" aria-label="核销说明" /></label>
            </div>
          </fieldset>
          <aside v-if="phase === 'failed'" class="warn-box" role="alert">核销失败（{{ errorCode || '金额不得超过剩余待收' }}）。</aside>
          <aside v-if="phase === 'unconfirmed'" class="warn-box" role="alert">
            <span>提交结果未确认，请勿重复提交。</span>
            <button type="button" :disabled="checking" @click="check">核对提交结果</button>
          </aside>
          <button type="submit" class="primary" :disabled="locked || (!isPositive(settleRecAmount) && !isPositive(settleAbsAmount))">确认核销</button>
        </form>
      </DialogContent>
    </DialogRoot>
  </section>
</template>

<style scoped>
.reimb-page { max-width:1140px; display:grid; gap:18px; }
.page-head, .summary-bar, .card-head, .card-foot, .drawer-head { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }
.page-head h1 { margin:4px 0 0; }.totals-row { display:flex; gap:12px; flex-wrap:wrap; }.totals-row :deep(.money) { font-size:24px; margin:4px 0 0; }
.summary-bar { padding:18px 20px; background:linear-gradient(135deg,var(--surface),var(--subtle)); }.tabs { display:flex; gap:4px; background:var(--bg); padding:4px; border-radius:var(--radius-md); flex-wrap:wrap; }.tabs button { min-height:34px; padding:0 10px; font-size:13px; color:var(--muted); border-radius:8px; }.tabs button.active { background:var(--surface); color:var(--accent); }
.cards-grid { display:grid; gap:14px; }.reimb-card { display:grid; gap:14px; padding:20px; }.card-head small { display:block; margin-left:0; font-size:12px; color:var(--muted); }.status-badge { padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; }.status-badge.open { background:var(--warn-soft); color:var(--warn); }.status-badge.partial { background:var(--transfer-soft); color:var(--transfer); }.status-badge.settled { background:var(--soft); color:var(--accent); }
.nums-4 { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; }.nums-4 > div { padding:10px; background:var(--subtle); border-radius:var(--radius-md); }.nums-4 small { display:block; margin-left:0; font-size:12px; color:var(--muted); }.nums-4 :deep(.money) { font-size:16px; margin:2px 0 0; }.settle-log { border-top:1px solid var(--line); padding-top:10px; display:grid; gap:6px; font-size:13px; color:var(--muted); }.settle-log li { display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; }.st-amts { display:flex; gap:10px; }.st-amts :deep(.money) { display:inline; font-size:13px; margin:0; color:var(--ink); }
.v5-shade, .v5-reimb-drawer { position:fixed; inset:0; z-index:30; }.v5-shade { background:rgba(29,29,31,.42); backdrop-filter:blur(4px); }.v5-reimb-drawer { left:auto; width:480px; max-width:100vw; background:var(--surface); color:var(--ink); overflow-y:auto; padding:20px 24px 26px; border-left:1px solid var(--line); box-shadow:var(--shadow-lg); display:grid; gap:14px; align-content:start; }.drawer-head h2 { margin:0; font-size:19px; display:flex; align-items:center; gap:6px; }.form-grid { display:grid; gap:12px; min-width:0; }.reimb-fieldset { display:block; border:0; margin:0; padding:0; min-width:0; }.row-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }.field { display:grid; gap:5px; font-size:13px; color:var(--muted); min-width:0; }.field input { min-height:40px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 10px; border-radius:var(--radius-md); font-size:14px; width:100%; min-width:0; max-width:100%; box-sizing:border-box; }.warn-box { padding:10px 12px; border-radius:var(--radius-md); background:var(--warn-soft); color:var(--warn); font-size:13px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }.muted { color:var(--muted); font-size:13px; margin:0; }
@media(max-width:767px) { .summary-bar { align-items:stretch; }.summary-bar .seg-tabs { width:100%; }.summary-bar .seg-tabs button { flex:1; }.nums-4 { grid-template-columns:repeat(2,minmax(0,1fr)); }.row-2 { grid-template-columns:1fr; }.reimb-card { padding:16px; }.v5-reimb-drawer { top:auto; width:100%; max-height:94dvh; border-left:none; border-radius:24px 24px 0 0; padding:16px 16px max(20px,env(safe-area-inset-bottom)); }.v5-reimb-drawer::before { content:''; width:42px; height:5px; border-radius:999px; background:var(--line-strong); margin:-4px auto 2px; }.field input { font-size:16px; min-height:44px; } }
</style>
