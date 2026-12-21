<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDownRight, ArrowLeftRight, ArrowUpRight, Bell, Briefcase, ChevronRight, Coins, RotateCcw, Settings2, ShoppingBag, Zap } from 'lucide-vue-next'
import { compareAmount, isPositive, isZero, subAmounts } from '../utils/decimal'
import MoneyText from './MoneyText.vue'
import TransactionDetailDrawer from './TransactionDetailDrawer.vue'
import { usePreferences } from './preferences'
import { SHELL_KEY } from './shell'
import { TX_KIND_LABELS, txAccountsSummary, txMemoParts, txMemoText, txPrimaryAmount, type TemplateRecord, type TransactionView } from './transactions'

type Summary = {
  income: string | null
  expenses: string | null
  net_assets: string | null
  operating_currency: string
  missing_exchange_rates: { date: string; currency: string }[]
}
type BudgetStrip = {
  total_amount: string | null
  spent: string | null
  remaining: string | null
  daily_available: string | null
  percent: string | null
  status: string
  currency: string
}
type TrendSeries = {
  year_month: string
  income: string | null
  expenses: string | null
  savings: string | null
  net_assets: string | null
}
type DailyPoint = {
  date: string
  income: string | null
  expenses: string | null
  net: string | null
}

const emit = defineEmits<{ lock: [locked: boolean] }>()
const prefs = usePreferences()
const shell = inject(SHELL_KEY, null)

const isMobile = ref(typeof window !== 'undefined' ? window.matchMedia('(max-width: 767px)').matches : false)
let mql: MediaQueryList | null = null
const onMediaChange = (e: MediaQueryListEvent) => { isMobile.value = e.matches }

const today = new Date()
const todayIso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
const fallbackMonth = todayIso.slice(0, 7)
const month = computed(() => shell?.activeMonth.value || fallbackMonth)
const monthLabel = computed(() => {
  const [y, m] = month.value.split('-')
  return `${y}年${Number(m)}月`
})

const summary = ref<Summary>()
const budgetStrip = ref<BudgetStrip | null>(null)
const trendSeries = ref<TrendSeries[]>([])
const dailyDays = ref<DailyPoint[]>([])
const localPendingRecurringCount = ref(0)
const localOpenReimbCount = ref(0)
const localOpenReimbTotals = ref<Record<string, string>>({})
const pendingRecurringCount = computed(() => shell ? shell.pendingRecCount.value : localPendingRecurringCount.value)
const openReimbCount = computed(() => shell ? shell.openReimbCount.value : localOpenReimbCount.value)
const openReimbTotals = computed(() => shell ? shell.openReimbTotals.value : localOpenReimbTotals.value)
const recent = ref<TransactionView[]>([])
const activeTxId = ref<string | null>(null)
const error = ref(false)

const netBalance = computed(() => {
  const s = summary.value
  if (!s || s.income === null || s.expenses === null) return null
  return subAmounts(s.income, s.expenses)
})

function decimalToCents(raw: string): bigint {
  const neg = raw.startsWith('-')
  const body = neg ? raw.slice(1) : raw
  const [i = '0', f = ''] = body.split('.')
  const cents = BigInt(i || '0') * 100n + BigInt((f + '00').slice(0, 2))
  return neg ? -cents : cents
}

const savingsRateText = computed(() => {
  const s = summary.value
  if (!s || !s.income || s.expenses === null || !isPositive(s.income) || netBalance.value === null) return '0.0'
  const incCents = decimalToCents(s.income)
  if (incCents <= 0n) return '0.0'
  const netCents = decimalToCents(netBalance.value)
  const scaled = (netCents * 1000n) / incCents
  const neg = scaled < 0n
  const abs = neg ? -scaled : scaled
  return `${neg ? '-' : ''}${abs / 10n}.${abs % 10n}`
})

const remainingDaysInMonth = computed(() => {
  const [y, m] = month.value.split('-').map(Number)
  const totalDays = new Date(y!, m!, 0).getDate()
  if (month.value === fallbackMonth) return Math.max(1, totalDays - today.getDate() + 1)
  return totalDays
})

const budgetPctNum = computed(() => {
  const pct = budgetStrip.value?.percent
  if (!pct) return 0
  return Math.min(100, Math.max(0, Number.parseInt(pct.split('.')[0] || '0', 10)))
})

const pinnedTemplates = computed(() => {
  const list = shell?.templates.value ?? []
  const pinned = list.filter(t => t.is_pinned)
  return pinned.length ? pinned : list.slice(0, 6)
})

const todoCount = computed(() => (pendingRecurringCount.value > 0 ? 1 : 0) + (openReimbCount.value > 0 ? 1 : 0))

const maxTrendFlow = computed(() => {
  let best = '1'
  for (const s of trendSeries.value) {
    if (s.income && isPositive(s.income) && compareAmount(s.income, best) > 0) best = s.income
    if (s.expenses && isPositive(s.expenses) && compareAmount(s.expenses, best) > 0) best = s.expenses
  }
  return best
})

function barHeightPct(val: string | null): string {
  if (!val || !isPositive(val)) return '4%'
  const v = decimalToCents(val)
  const top = decimalToCents(maxTrendFlow.value) || 1n
  const pct = Number((v * 100n) / top)
  return `${Math.min(100, Math.max(6, pct))}%`
}

const calendarOffset = computed(() => {
  const [y, m] = month.value.split('-').map(Number)
  const dayOfWeek = new Date(y!, m! - 1, 1).getDay()
  return (dayOfWeek + 6) % 7 // Monday = 0
})

function calHeatClass(d: DailyPoint): string {
  if (d.net === null || isZero(d.net)) return ''
  if (!d.net.startsWith('-')) return 'lvl-pos'
  const cents = decimalToCents(d.net.slice(1))
  if (cents >= 100000n) return 'lvl-3'
  if (cents >= 20000n) return 'lvl-2'
  return 'lvl-1'
}

function compactNet(net: string | null): string {
  if (net === null) return '?'
  if (isZero(net)) return '·'
  if (prefs.hidden) return '••'
  const neg = net.startsWith('-')
  const intPart = (neg ? net.slice(1) : net).split('.')[0] || '0'
  return `${neg ? '-' : '+'}${intPart}`
}

function kindChipClass(kind: string): string {
  if (kind === 'expense' || kind === 'split') return 'expense'
  if (kind === 'income' || kind === 'refund') return 'income'
  if (kind === 'transfer') return 'transfer'
  return 'warn'
}

function txAmountColor(kind: string): string {
  if (kind === 'income' || kind === 'refund') return 'c-income'
  if (kind === 'expense' || kind === 'split') return 'c-expense'
  if (kind === 'transfer') return 'c-transfer'
  return 'c-warn'
}

function txIconComponent(kind: string) {
  if (kind === 'income') return Coins
  if (kind === 'refund') return RotateCcw
  if (kind === 'transfer') return ArrowLeftRight
  if (kind.startsWith('reimb')) return Briefcase
  return ShoppingBag
}

let reqId = 0
async function refresh() {
  const id = ++reqId
  error.value = false
  const ym = month.value
  const [y, m] = ym.split('-').map(Number)
  const lastDay = String(new Date(y!, m!, 0).getDate()).padStart(2, '0')
  try {
    const [sumRes, txRes] = await Promise.all([
      fetch(`/api/v1/reports/summary?first=${ym}-01&last=${ym}-${lastDay}`, { cache: 'no-store' }),
      fetch(`/api/v1/transactions?limit=5&start_date=${ym}-01&end_date=${ym}-${lastDay}`, { cache: 'no-store' }),
    ])
    if (!sumRes.ok) throw new Error()
    if (id !== reqId) return
    summary.value = await sumRes.json()
    if (txRes.ok) {
      const txData = await txRes.json()
      recent.value = txData.items ?? []
    }

    // Secondary progressive widgets (all real v5 APIs)
    fetch(`/api/v1/budgets/${ym}`, { cache: 'no-store' })
      .then(r => (r.ok ? r.json() : null))
      .then(data => { if (id === reqId) budgetStrip.value = data?.total_amount ? data : null })
      .catch(() => {})
    if (!shell) {
      fetch('/api/v1/recurring/runs?status=pending_confirm', { cache: 'no-store' })
        .then(r => (r.ok ? r.json() : null))
        .then(data => { if (id === reqId) localPendingRecurringCount.value = data?.runs?.length ?? 0 })
        .catch(() => {})
      fetch('/api/v1/reimbursements', { cache: 'no-store' })
        .then(r => (r.ok ? r.json() : null))
        .then(data => {
          if (id !== reqId || !data) return
          localOpenReimbCount.value = (data.items ?? []).filter((i: { status: string }) => i.status !== 'settled').length
          localOpenReimbTotals.value = data.open_totals ?? {}
        })
        .catch(() => {})
    }
    fetch(`/api/v1/reports/trend?end_month=${ym}&months=6`, { cache: 'no-store' })
      .then(r => (r.ok ? r.json() : null))
      .then(data => { if (id === reqId && data?.series) trendSeries.value = data.series })
      .catch(() => {})
    fetch(`/api/v1/reports/daily-net?year_month=${ym}`, { cache: 'no-store' })
      .then(r => (r.ok ? r.json() : null))
      .then(data => { if (id === reqId && data?.days) dailyDays.value = data.days })
      .catch(() => {})
  } catch {
    if (id === reqId) error.value = true
  }
}

function onDuplicate(preset: TemplateRecord) {
  activeTxId.value = null
  shell?.openComposer(preset)
}

function onDetailChanged() {
  refresh()
  if (shell) shell.ledgerTick.value += 1
}

watch(month, () => refresh())
if (shell) watch(shell.ledgerTick, () => refresh())

onMounted(() => {
  if (typeof window !== 'undefined') {
    mql = window.matchMedia('(max-width: 767px)')
    isMobile.value = mql.matches
    mql.addEventListener('change', onMediaChange)
  }
  refresh()
})
onBeforeUnmount(() => {
  mql?.removeEventListener('change', onMediaChange)
})
</script>

<template>
  <section class="home-page">
    <p v-if="shell?.lastNotice.value" class="notice-pill" role="status">{{ shell.lastNotice.value }}</p>
    <section v-if="error" class="panel" role="alert">
      暂时无法读取，请检查账本投影。
      <button type="button" class="secondary-btn" @click="refresh">重新检查</button>
    </section>

    <template v-if="summary">
      <aside v-if="summary.missing_exchange_rates.length" class="panel warn-strip" role="alert">
        <span>
          部分金额待折算，请补录汇率：
          <strong v-for="item in summary.missing_exchange_rates" :key="item.date + item.currency">{{ item.date }} {{ item.currency }} </strong>
        </span>
        <button type="button" class="secondary-btn btn-xs" @click="$router.push('/currencies')">补录汇率</button>
      </aside>

      <!-- MOBILE COMPACT SINGLE-HERO VIEW -->
      <template v-if="isMobile">
        <section class="panel mob-hero">
          <button type="button" class="mob-hero-main" aria-label="净资产概览，查看账户与资产" @click="$router.push('/accounts')">
          <div class="mob-hero-top">
            <div class="mob-hero-copy">
              <div class="kpi-label"><span>总净资产</span><span class="v5-chip brand">{{ monthLabel }}</span></div>
              <div class="kpi-val mob-hero-val"><MoneyText :value="summary.net_assets" :currency="summary.operating_currency" /></div>
              <span class="mob-growth" :class="savingsRateText.startsWith('-') ? 'c-expense' : 'c-income'">{{ savingsRateText.startsWith('-') ? '↓' : '↑' }} 储蓄率 {{ savingsRateText }}%</span>
            </div>
            <div class="mob-health-ring" :style="{ background: `conic-gradient(var(--accent) ${budgetPctNum}%, var(--subtle) 0)` }"><div><strong>{{ budgetPctNum || 0 }}%</strong><small>预算使用</small></div></div>
          </div>
          <div class="mob-inline-metrics">
            <span>收入 <strong class="c-income"><MoneyText :value="summary.income" :currency="summary.operating_currency" /></strong></span>
            <span>支出 <strong class="c-expense"><MoneyText :value="summary.expenses" :currency="summary.operating_currency" /></strong></span>
            <span>结余 <strong class="c-transfer"><MoneyText :value="netBalance" :currency="summary.operating_currency" /></strong></span>
          </div>
          </button>
          <div v-if="budgetStrip && budgetStrip.total_amount" class="mob-budget" role="button" tabindex="0" aria-label="查看预算" @click="$router.push('/budgets')" @keydown.enter="$router.push('/budgets')" @keydown.space.prevent="$router.push('/budgets')">
            <div class="mob-budget-row">
              <span class="c-muted">预算剩余 <strong class="ink-val"><MoneyText :value="budgetStrip.remaining" :currency="budgetStrip.currency" /></strong></span>
              <span v-if="budgetStrip.daily_available">今日可用 <strong><MoneyText :value="budgetStrip.daily_available" :currency="budgetStrip.currency" /></strong></span>
            </div>
            <div class="progress-track"><div class="progress-fill" :class="budgetStrip.status" :style="{ width: `${budgetPctNum}%` }" /></div>
          </div>
        </section>

        <button
          v-if="todoCount > 0"
          type="button"
          class="panel mob-todo-banner"
          @click="$router.push(pendingRecurringCount > 0 ? '/recurring' : '/reimbursements')"
        >
          <span class="flex items-center gap-2">
            <Bell :size="15" class="c-warn" />
            待处理事项（{{ todoCount }} 项：
            <template v-if="pendingRecurringCount > 0">周期确认 {{ pendingRecurringCount }} 笔</template>
            <template v-if="pendingRecurringCount > 0 && openReimbCount > 0"> · </template>
            <template v-if="openReimbCount > 0">待报销 {{ openReimbCount }} 笔</template>
            ）
          </span>
          <ChevronRight :size="16" class="c-muted" />
        </button>

        <section v-if="shell" class="panel mob-tpl-card" aria-label="首页快捷模板">
          <div class="mob-tpl-head">
            <span class="flex items-center gap-1"><Zap :size="14" class="c-brand" />快捷记账模板</span>
            <button type="button" class="link-mini" @click="shell.openTemplateManager()"><Settings2 :size="13" />管理模板</button>
          </div>
          <div v-if="pinnedTemplates.length" class="mob-tpl-scroll">
            <button
              v-for="tpl in pinnedTemplates"
              :key="tpl.id"
              type="button"
              class="v5-chip brand tpl-pill"
              @click="shell.openComposer(tpl)"
            >
              <span>{{ tpl.icon ? tpl.icon + ' ' : '' }}{{ tpl.name }}</span>
              <MoneyText v-if="tpl.payload.amount" :value="tpl.payload.amount" :currency="tpl.payload.currency || summary.operating_currency" />
            </button>
          </div>
          <button v-else type="button" class="v5-chip tpl-pill" @click="shell.openTemplateManager()">＋ 新建常用模板</button>
        </section>

        <section class="panel mob-recent-card" aria-label="最近流水">
          <div class="card-head" style="margin-bottom: 6px;">
            <h2 class="card-title">最近流水</h2>
            <button type="button" class="link-mini" @click="$router.push('/transactions')">全部 <ChevronRight :size="14" /></button>
          </div>
          <div v-if="recent.length" class="mob-tx-list">
            <button v-for="tx in recent" :key="tx.id" type="button" class="mob-tx-row" @click="activeTxId = tx.id">
              <div class="mob-tx-left">
                <span class="tx-icon" :class="tx.tx_kind">
                  <component :is="txIconComponent(tx.tx_kind)" :size="16" />
                </span>
                <div class="mob-tx-meta">
                  <strong class="tx-title-ellipsis">{{ txAccountsSummary(tx) }}</strong>
                  <span class="tx-sub-ellipsis">
                    {{ tx.tx_date.slice(5) }}<template v-if="txMemoText(tx)"> · {{ txMemoText(tx) }}</template>
                  </span>
                </div>
              </div>
              <span class="tx-amt-col" :class="txAmountColor(tx.tx_kind)">
                <span v-if="txPrimaryAmount(tx).sign">{{ txPrimaryAmount(tx).sign }}</span>
                <MoneyText :value="txPrimaryAmount(tx).amount" :currency="txPrimaryAmount(tx).currency" />
              </span>
            </button>
          </div>
          <p v-else class="empty-hint">{{ monthLabel }}暂无流水记录</p>
        </section>
      </template>

      <!-- DESKTOP 3-ROW WORKBENCH -->
      <template v-else>
        <!-- Row 1: Apple-style net worth hero -->
        <section class="panel desktop-hero" role="button" tabindex="0" aria-label="净资产概览" @click="$router.push('/accounts')" @keydown.enter="$router.push('/accounts')" @keydown.space.prevent="$router.push('/accounts')">
          <div class="desktop-hero-copy">
            <div class="kpi-label"><span>总净资产</span><span class="v5-chip brand">{{ monthLabel }}</span></div>
            <div class="desktop-hero-value"><MoneyText :value="summary.net_assets" :currency="summary.operating_currency" /></div>
            <p>估值日汇率 · 点击进入账户与资产</p>
          </div>
          <div class="desktop-hero-ring" :style="{ background: `conic-gradient(var(--accent) ${budgetPctNum}%, rgba(255,255,255,.14) 0)` }"><div><strong>{{ budgetPctNum || 0 }}%</strong><span>预算使用</span></div></div>
        </section>
        <div class="kpis kpi-strip">
          <article class="panel kpi-card">
            <div class="kpi-label"><span>本月收入</span><span class="kpi-icon income"><ArrowUpRight :size="15" /></span></div>
            <div class="kpi-val c-income"><MoneyText :value="summary.income" :currency="summary.operating_currency" /></div>
            <div class="kpi-meta">不含报销回款与退款</div>
          </article>
          <article class="panel kpi-card">
            <div class="kpi-label"><span>本月支出</span><span class="kpi-icon expense"><ArrowDownRight :size="15" /></span></div>
            <div class="kpi-val c-expense"><MoneyText :value="summary.expenses" :currency="summary.operating_currency" /></div>
            <div class="kpi-meta">退款已自动冲减</div>
          </article>
          <article class="panel kpi-card">
            <div class="kpi-label"><span>本月结余</span><span class="v5-chip brand">储蓄率 {{ savingsRateText }}%</span></div>
            <div class="kpi-val c-transfer"><MoneyText :value="netBalance" :currency="summary.operating_currency" /></div>
            <div class="kpi-meta">收入减净支出 · 确定性计算</div>
          </article>
          <article class="panel kpi-card clickable" role="button" tabindex="0" @click="$router.push('/budgets')" @keydown.enter="$router.push('/budgets')">
            <div class="kpi-label"><span>本月预算</span><span class="c-muted">查看 ›</span></div>
            <div class="kpi-val"><MoneyText v-if="budgetStrip" :value="budgetStrip.remaining" :currency="budgetStrip.currency" /><span v-else>未设置</span></div>
            <div class="kpi-meta">剩余可用额度</div>
          </article>
        </div>

        <!-- Row 2: 6-Month Vertical Paired Bar Chart + Budget & Todos -->
        <div class="v5-grid-2">
          <section class="panel" aria-label="近 6 个月收支趋势">
            <div class="card-head">
              <div>
                <h2 class="card-title">近 6 个月收支趋势</h2>
                <p class="card-sub">统一交易日汇率口径 · 确定性投影</p>
              </div>
              <div class="chart-legend">
                <span class="c-income">● 收入</span>
                <span class="c-expense">● 支出</span>
              </div>
            </div>
            <div v-if="trendSeries.length" class="bar-chart">
              <button
                v-for="item in trendSeries"
                :key="item.year_month"
                type="button"
                class="bar-col"
                :title="`${item.year_month} 收入 ${item.income ?? '待折算'} / 支出 ${item.expenses ?? '待折算'}`"
                @click="$router.push('/reports')"
              >
                <div class="bar-pair">
                  <div class="bar-in" :style="{ height: barHeightPct(item.income) }" />
                  <div class="bar-out" :style="{ height: barHeightPct(item.expenses) }" />
                </div>
                <span class="bar-lbl">{{ Number(item.year_month.slice(5)) }}月</span>
              </button>
            </div>
            <p v-else class="empty-hint">正在加载趋势数据…</p>
          </section>

          <section class="panel budget-todo-card">
            <div>
              <div class="card-head" style="margin-bottom: 8px;">
                <h2 class="card-title">本月预算执行</h2>
                <button type="button" class="link-mini" @click="$router.push('/budgets')">管理 ›</button>
              </div>
              <template v-if="budgetStrip && budgetStrip.total_amount">
                <div class="budget-hero-line">
                  <span class="budget-used-pair">
                    <MoneyText :value="budgetStrip.spent" :currency="budgetStrip.currency" />
                    <span class="budget-of">/ <MoneyText :value="budgetStrip.total_amount" :currency="budgetStrip.currency" /></span>
                  </span>
                  <span class="v5-chip" :class="budgetStrip.status === 'over' ? 'expense' : budgetStrip.status === 'warning' ? 'warn' : 'brand'">
                    {{ budgetStrip.percent ? budgetStrip.percent + '%' : '待折算' }}
                  </span>
                </div>
                <div class="progress-track">
                  <div class="progress-fill" :class="budgetStrip.status" :style="{ width: `${budgetPctNum}%` }" />
                </div>
                <div class="budget-sub-row">
                  <span>本月剩余 {{ remainingDaysInMonth }} 天</span>
                  <span v-if="budgetStrip.daily_available">
                    日均可用 <strong class="ink-val"><MoneyText :value="budgetStrip.daily_available" :currency="budgetStrip.currency" /></strong>
                  </span>
                </div>
              </template>
              <div v-else class="budget-empty">
                <span class="card-sub">本月尚未设置总预算，设置后可实时跟踪日均可用额度。</span>
                <button type="button" class="secondary-btn btn-xs" @click="$router.push('/budgets')">设置预算</button>
              </div>
            </div>

            <div class="todo-box">
              <div class="todo-heading">待办提醒</div>
              <div v-if="pendingRecurringCount > 0" class="todo-row warn-bg">
                <span>周期记账待确认：<strong>{{ pendingRecurringCount }}</strong> 笔</span>
                <button type="button" class="primary btn-xs" @click="$router.push('/recurring')">核对入账</button>
              </div>
              <div v-if="openReimbCount > 0" class="todo-row subtle-bg">
                <span>
                  待报销 / AA：<strong>{{ openReimbCount }}</strong> 笔
                  <template v-for="(val, code) in openReimbTotals" :key="code">
                    · <MoneyText :value="val" :currency="code" />
                  </template>
                </span>
                <button type="button" class="secondary-btn btn-xs" @click="$router.push('/reimbursements')">分次核销</button>
              </div>
              <div v-if="pendingRecurringCount === 0 && openReimbCount === 0" class="todo-clear">
                ✓ 暂无待处理周期或报销提醒
              </div>
            </div>
          </section>
        </div>

        <!-- Row 3: Recent Transactions (+ Quick Templates) & Daily Net Spending Calendar -->
        <div class="v5-grid-2">
          <section class="panel" aria-label="最近流水">
            <div class="card-head">
              <h2 class="card-title">{{ monthLabel }}最近流水</h2>
              <button type="button" class="link-mini" @click="$router.push('/transactions')">查看全部 ›</button>
            </div>
            <div v-if="recent.length" class="table-wrap">
              <table class="mini-tx-table">
                <thead>
                  <tr>
                    <th>日期</th>
                    <th>类型</th>
                    <th>分类与账户</th>
                    <th class="right num">金额</th>
                    <th>商户与备注</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="tx in recent" :key="tx.id" @click="activeTxId = tx.id">
                    <td class="c-muted nowrap">{{ tx.tx_date.slice(5) }}</td>
                    <td class="nowrap"><span class="v5-chip" :class="kindChipClass(tx.tx_kind)">{{ TX_KIND_LABELS[tx.tx_kind] || tx.tx_kind }}</span></td>
                    <td class="account-cell">{{ txAccountsSummary(tx) }}</td>
                    <td class="right num nowrap fw-bold" :class="txAmountColor(tx.tx_kind)">
                      <span v-if="txPrimaryAmount(tx).sign">{{ txPrimaryAmount(tx).sign }}</span>
                      <MoneyText :value="txPrimaryAmount(tx).amount" :currency="txPrimaryAmount(tx).currency" />
                    </td>
                    <td class="memo-cell">
                      <div v-if="txMemoParts(tx).primary" class="memo-main">
                        <strong class="row-title">{{ txMemoParts(tx).primary }}</strong>
                        <span v-if="txMemoParts(tx).secondary" class="row-sub">· {{ txMemoParts(tx).secondary }}</span>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="empty-hint">{{ monthLabel }}暂无流水记录，按 N 键即可快速记一笔。</p>

            <!-- Compact Quick Templates Strip -->
            <div v-if="shell" class="desk-tpl-bar" aria-label="首页快捷模板">
              <span class="tpl-bar-label"><Zap :size="14" class="c-brand" />快捷模板</span>
              <div class="tpl-bar-pills">
                <button
                  v-for="tpl in pinnedTemplates"
                  :key="tpl.id"
                  type="button"
                  class="v5-chip brand tpl-pill"
                  @click="shell.openComposer(tpl)"
                >
                  <span>{{ tpl.icon ? tpl.icon + ' ' : '' }}{{ tpl.name }}</span>
                  <MoneyText v-if="tpl.payload.amount" :value="tpl.payload.amount" :currency="tpl.payload.currency || summary.operating_currency" />
                </button>
                <span v-if="!pinnedTemplates.length" class="card-sub">尚未保存快捷模板</span>
              </div>
              <button type="button" class="link-mini" @click="shell.openTemplateManager()"><Settings2 :size="13" />管理模板</button>
            </div>
          </section>

          <section class="panel" aria-label="每日净收支日历">
            <div class="card-head">
              <div>
                <h2 class="card-title">每日净收支日历</h2>
                <p class="card-sub">收入正 · 支出负 · 不含转账 · 交易日汇率</p>
              </div>
              <button type="button" class="link-mini" @click="$router.push('/reports')">详表 ›</button>
            </div>
            <div class="cal-grid">
              <div v-for="w in ['一', '二', '三', '四', '五', '六', '日']" :key="w" class="cal-hd">{{ w }}</div>
              <div v-for="n in calendarOffset" :key="'pad-' + n" class="cal-blank" />
              <div
                v-for="d in dailyDays"
                :key="d.date"
                class="cal-cell"
                :class="[calHeatClass(d), { today: d.date === todayIso }]"
                :title="`${d.date} 净收支 ${prefs.hidden ? '••••' : (d.net ?? '待折算')}`"
                @click="$router.push('/reports')"
              >
                <div class="cal-d">{{ Number(d.date.slice(8, 10)) }}</div>
                <div class="cal-v" :class="d.net && !isZero(d.net) ? (d.net.startsWith('-') ? 'c-expense' : 'c-income') : 'c-muted'">
                  {{ compactNet(d.net) }}
                </div>
              </div>
            </div>
          </section>
        </div>
      </template>
    </template>

    <TransactionDetailDrawer
      :tx-id="activeTxId"
      @close="activeTxId = null"
      @select="id => activeTxId = id"
      @changed="onDetailChanged"
      @duplicate="onDuplicate"
      @template-saved="shell?.reloadTemplates()"
      @lock="emit('lock', $event)"
    />
  </section>
</template>

<style scoped>
.home-page { display: grid; gap: 18px; }
.desktop-hero {
  min-height: 196px; display: flex; align-items: center; justify-content: space-between; gap: 24px;
  padding: 30px 34px; color: #fff; border-color: transparent; cursor: pointer; overflow: hidden; position: relative;
  background:
    radial-gradient(circle at 78% 18%, rgba(48, 201, 133, .18), transparent 34%),
    radial-gradient(circle at 12% 110%, rgba(120, 140, 255, .12), transparent 42%),
    linear-gradient(135deg, #1c1c1e 0%, #2b2d30 52%, #34383b 100%);
  box-shadow: 0 18px 48px rgba(29, 29, 31, .18), inset 0 1px 0 rgba(255, 255, 255, .08);
  transition: transform .2s ease, box-shadow .2s ease;
}
.desktop-hero:hover { transform: translateY(-2px); box-shadow: 0 24px 56px rgba(29, 29, 31, .22), inset 0 1px 0 rgba(255, 255, 255, .08); }
.desktop-hero::after { content: ''; position: absolute; width: 360px; height: 360px; border-radius: 50%; right: -90px; top: -150px; border: 1px solid rgba(255, 255, 255, .07); }
.desktop-hero-copy { position: relative; z-index: 1; min-width: 0; }.desktop-hero .kpi-label { color: #b8b8bf; }.desktop-hero .v5-chip { background: rgba(48, 201, 133, .16); color: #70dfac; }
.desktop-hero-value { font-size: 40px; font-weight: 700; letter-spacing: -.04em; margin-top: 12px; line-height: 1.15; }.desktop-hero-value .money { color: #fff; font-size: inherit; margin: 0; }.desktop-hero p { color: #aeb0b6; font-size: 12.5px; margin: 12px 0 0; }
.desktop-hero-ring { width: 128px; height: 128px; border-radius: 50%; display: grid; place-items: center; flex-shrink: 0; position: relative; z-index: 1; box-shadow: 0 10px 30px rgba(0, 0, 0, .18); }
.desktop-hero-ring > div { width: 104px; height: 104px; border-radius: 50%; display: grid; place-content: center; text-align: center; background: rgba(31, 32, 35, .86); box-shadow: inset 0 1px 0 rgba(255, 255, 255, .06); }
.desktop-hero-ring strong { font-size: 22px; line-height: 1.1; color: #fff; }.desktop-hero-ring span { display: block; margin-top: 3px; font-size: 10px; color: #aeb0b6; }
.kpi-strip .kpi-card { min-height: 122px; transition: transform .18s ease, box-shadow .18s ease, border-color .18s ease; }
.kpi-strip .kpi-card:hover { transform: translateY(-2px); box-shadow: 0 14px 34px rgba(29, 29, 31, .08); }
.kpi-icon { width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center; flex: none; }
.kpi-icon.income { background: var(--income-soft); color: var(--income); }
.kpi-icon.expense { background: var(--expense-soft); color: var(--expense); }
.mob-hero-top { display: flex; justify-content: space-between; gap: 12px; align-items: center; }
.mob-hero-copy { min-width: 0; }
.mob-growth { font-size: 12px; font-weight: 600; }
.mob-health-ring { width: 72px; height: 72px; border-radius: 50%; display: grid; place-items: center; flex-shrink: 0; box-shadow: inset 0 0 0 1px var(--line); }
.mob-health-ring > div { width: 58px; height: 58px; border-radius: 50%; background: var(--surface); display: grid; place-content: center; text-align: center; }
.mob-health-ring strong { font-size: 16px; line-height: 1.1; }
.mob-health-ring small { margin: 0; font-size: 8.5px; color: var(--muted-2); }
.mob-hero { display: grid; gap: 0; }
.mob-hero-main {
  display: grid; gap: 10px; width: 100%; padding: 0; min-height: 0;
  background: transparent; color: inherit; font-weight: inherit; text-align: left;
  border-radius: 0; justify-content: stretch;
}
.mob-hero-main:hover:not(:disabled), .mob-hero-main:active:not(:disabled) { background: transparent; color: inherit; transform: none; }
.notice-pill {
  margin: 0; padding: 7px 12px; border-radius: var(--radius-md);
  background: var(--soft); color: var(--brand-text); font-size: 13px; font-weight: 600;
}
.warn-strip {
  display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  background: var(--warn-soft); border-color: transparent; color: var(--warn); font-size: 13px;
}
.btn-xs { min-height: 28px; padding: 3px 9px; font-size: 12px; }
.link-mini { min-height: 26px; padding: 2px 6px; font-size: 12px; color: var(--muted); gap: 3px; }
.ink-val { color: var(--ink); }
.ink-val :deep(.money), .mob-budget-row :deep(.money), .mob-inline-metrics :deep(.money), .budget-used-pair :deep(.money), .todo-row :deep(.money), .tpl-pill :deep(.money), .tx-amt-col :deep(.money), .mini-tx-table :deep(.money) {
  display: inline; font-size: inherit; margin: 0; color: inherit;
}

/* Desktop KPI & Cards */
.kpi-card.clickable { cursor: pointer; transition: border-color .15s; }
.kpi-card.clickable:hover { border-color: var(--accent); }

/* Vertical Paired Bar Chart */
.chart-legend { display: flex; gap: 10px; font-size: 12px; font-weight: 600; }
.bar-chart {
  display: flex; align-items: flex-end; justify-content: space-between;
  gap: 10px; height: 152px; padding-top: 10px;
}
.bar-col {
  flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: flex-end;
  gap: 6px; height: 100%; padding: 4px 2px; border-radius: var(--radius-sm);
}
.bar-pair {
  display: flex; align-items: flex-end; justify-content: center;
  gap: 4px; height: 116px; width: 100%;
}
.bar-in { width: 14px; border-radius: 4px 4px 0 0; background: var(--income); opacity: .78; transition: height .25s; }
.bar-out { width: 14px; border-radius: 4px 4px 0 0; background: var(--expense); opacity: .84; transition: height .25s; }
.bar-lbl { font-size: 11.5px; color: var(--muted-2); }

/* Budget + Todos Card */
.budget-todo-card { display: flex; flex-direction: column; justify-content: space-between; gap: 14px; }
.budget-hero-line { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 8px; }
.budget-used-pair { font-size: 20px; font-weight: 700; color: var(--ink); }
.budget-of { font-size: 13px; font-weight: 500; color: var(--muted-2); margin-left: 4px; }
.budget-sub-row {
  display: flex; justify-content: space-between; align-items: center;
  font-size: 12px; color: var(--muted); margin-top: 8px;
}
.budget-empty { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 0; }
.todo-box {
  border-top: 1px solid var(--line); padding-top: 12px;
  display: flex; flex-direction: column; gap: 8px;
}
.todo-heading { font-size: 12px; font-weight: 700; color: var(--muted); }
.todo-row {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 8px 10px; border-radius: var(--radius-md); font-size: 12.5px;
}
.todo-row.warn-bg { background: var(--warn-soft); color: var(--ink); }
.todo-row.subtle-bg { background: var(--subtle); color: var(--ink); }
.todo-clear { font-size: 12.5px; color: var(--muted-2); }

/* Mini Recent Table + Quick Templates */
.table-wrap { overflow-x: auto; }
.mini-tx-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.mini-tx-table th {
  text-align: left; font-size: 11.5px; font-weight: 600; color: var(--muted-2);
  padding: 8px 10px; border-bottom: 1px solid var(--line); background: var(--subtle);
}
.mini-tx-table th.right, .mini-tx-table td.right { text-align: right; }
.mini-tx-table th.num, .mini-tx-table td.num { padding-right: 16px; }
.mini-tx-table td { padding: 9px 10px; border-bottom: 1px solid var(--line); vertical-align: middle; }
.mini-tx-table tbody tr { cursor: pointer; transition: background .1s; }
.mini-tx-table tbody tr:hover { background: var(--hover); }
.mini-tx-table tbody tr:last-child td { border-bottom: none; }
.account-cell { color: var(--ink); font-weight: 500; }
.memo-main { display: flex; align-items: baseline; gap: 5px; flex-wrap: wrap; }
.row-title { font-weight: 600; color: var(--ink); font-size: 13px; }
.row-sub { font-size: 11.5px; color: var(--muted-2); }
.nowrap { white-space: nowrap; }
.fw-bold { font-weight: 700; }

.desk-tpl-bar {
  margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line);
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
}
.tpl-bar-label { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; font-weight: 700; color: var(--muted); flex-shrink: 0; }
.tpl-bar-pills { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; flex: 1; }
.tpl-pill { min-height: 28px; padding: 4px 10px; font-size: 12px; border-radius: var(--radius-sm); }

/* Calendar */
.cal-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 5px; }
.cal-hd { text-align: center; font-size: 11px; color: var(--muted-2); padding-bottom: 4px; font-weight: 600; }
.cal-blank { min-height: 44px; }
.cal-cell {
  border-radius: 7px; padding: 6px 3px; text-align: center; border: 1px solid transparent;
  background: var(--subtle); cursor: pointer; transition: border-color .12s; min-height: 44px;
}
.cal-cell:hover { border-color: var(--accent); }
.cal-cell.lvl-pos { background: var(--income-soft); }
.cal-cell.lvl-1 { background: rgba(21, 156, 100, 0.14); }
.cal-cell.lvl-2 { background: rgba(227, 139, 46, 0.18); }
.cal-cell.lvl-3 { background: rgba(223, 98, 92, 0.18); }
.cal-cell.today { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.cal-d { font-weight: 600; font-size: 11.5px; color: var(--ink); line-height: 1.2; }
.cal-v { font-size: 10px; margin-top: 3px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* Mobile Single-Hero Compact Layout */
.mob-hero { display: grid; gap: 6px; }
.mob-hero-val { font-size: 28px; margin-top: 2px; line-height: 1.15; }
.mob-inline-metrics {
  display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
  font-size: 12.5px; color: var(--muted); margin-top: 2px;
}
.mob-net-link {
  min-height: 24px; padding: 0; font-size: 12.5px; color: var(--muted); font-weight: 400;
}
.mob-net-link strong { color: var(--ink); font-weight: 700; }
.mob-budget { margin-top: 8px; padding-top: 10px; border-top: 1px solid var(--line); display: grid; gap: 6px; cursor: pointer; }
.mob-budget-row { display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--muted); }

.mob-todo-banner {
  width: 100%; justify-content: space-between; padding: 11px 14px;
  font-size: 13px; font-weight: 600; color: var(--ink); text-align: left;
}
.mob-tpl-card { padding: 12px 14px; display: grid; gap: 8px; }
.mob-tpl-head { display: flex; align-items: center; justify-content: space-between; font-size: 12px; font-weight: 700; color: var(--muted); }
.mob-tpl-scroll { display: flex; gap: 7px; overflow-x: auto; padding-bottom: 2px; }

.mob-recent-card { padding: 12px 14px; }
.mob-tx-list { display: flex; flex-direction: column; }
.mob-tx-row {
  width: 100%; justify-content: space-between; gap: 10px; padding: 10px 0;
  border-bottom: 1px solid var(--line); border-radius: 0; text-align: left; font-weight: 400; color: var(--ink);
}
.mob-tx-row:last-child { border-bottom: none; }
.mob-tx-left { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1; }
.tx-icon {
  width: 36px; height: 36px; border-radius: 11px; background: var(--subtle);
  display: grid; place-items: center; flex-shrink: 0;
}
.tx-icon.expense, .tx-icon.split { background: var(--expense-soft); color: var(--expense); }
.tx-icon.income, .tx-icon.refund { background: var(--income-soft); color: var(--income); }
.tx-icon.transfer { background: var(--transfer-soft); color: var(--transfer); }
.mob-tx-meta { min-width: 0; display: grid; gap: 1px; }
.tx-title-ellipsis { font-size: 13.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tx-sub-ellipsis { font-size: 11.5px; color: var(--muted-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tx-amt-col { font-weight: 700; font-size: 13.5px; white-space: nowrap; }
@media (max-width: 767px) {
  .desktop-hero { min-height: 168px; padding: 24px; }
  .desktop-hero-value { font-size: 32px; }
  .desktop-hero-ring { width: 108px; height: 108px; }
  .desktop-hero-ring > div { width: 86px; height: 86px; }
  .desktop-hero-ring strong { font-size: 19px; }
  .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .mob-hero-val { font-size: 30px; }
}
</style>
