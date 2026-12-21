<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { AlertTriangle, ChevronRight } from 'lucide-vue-next'
import { compareAmount, isPositive, isZero } from '../utils/decimal'
import AccountLedgerDrawer from './AccountLedgerDrawer.vue'
import MoneyText from './MoneyText.vue'
import { usePreferences } from './preferences'
import { SHELL_KEY } from './shell'

const prefs = usePreferences()
const shell = inject(SHELL_KEY, null)

const now = new Date()
const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
const yearMonth = ref(shell?.activeMonth.value || todayIso.slice(0, 7))
if (shell) {
  watch(shell.activeMonth, val => { if (val && val !== yearMonth.value) yearMonth.value = val })
}
const calendarOffset = computed(() => {
  const [y, m] = yearMonth.value.split('-').map(Number)
  return (new Date(y!, m! - 1, 1).getDay() + 6) % 7
})
const tab = ref<'analytics' | 'review' | 'statements'>('analytics')
const statementKind = ref<'balance_sheet' | 'income_statement' | 'trial_balance'>('balance_sheet')
const statementView = ref<'converted' | 'original'>('converted')

const monthBounds = computed(() => {
  const [y, m] = yearMonth.value.split('-').map(Number)
  const lastDay = new Date(y!, m!, 0).getDate()
  return { first: `${yearMonth.value}-01`, last: `${yearMonth.value}-${String(lastDay).padStart(2, '0')}` }
})

type DailyData = {
  year_month: string
  operating_currency: string
  days: { date: string; income: string | null; expenses: string | null; net: string | null }[]
  missing_exchange_rates: { date: string; currency: string; amount: string }[]
}
type TrendData = {
  operating_currency: string
  series: { year_month: string; income: string | null; expenses: string | null; savings: string | null; net_assets: string | null }[]
  missing_exchange_rates: { date: string; currency: string; amount: string }[]
}
type ReviewData = {
  year_month: string
  previous_month: string
  operating_currency: string
  income: string | null
  expenses: string | null
  savings: string | null
  savings_rate: string | null
  expense_mom_rate: string | null
  income_mom_rate: string | null
  top_categories: { account: string; alias: string; amount: string; share: string | null }[]
  top_payees: { payee: string; count: number; amount: string }[]
  missing_exchange_rates: { date: string; currency: string; amount: string }[]
}
type StatementData = {
  kind: string
  view: string
  first: string
  last: string
  operating_currency: string
  sections: {
    key: string
    label: string
    converted_total: string | null
    original_totals: Record<string, string>
    rows: { account: string; alias: string; root_type: string; converted: string | null; balances: Record<string, string> }[]
  }[]
  totals: Record<string, string | null>
  fx_translation_diff: string | null
  missing_exchange_rates: { date: string; currency: string; amount: string }[]
}

const daily = ref<DailyData | null>(null)
const trend = ref<TrendData | null>(null)
const review = ref<ReviewData | null>(null)
const statement = ref<StatementData | null>(null)
const loadError = ref(false)
const inspectingAccount = ref<string | null>(null)

function formatRatePct(rate: string | null): string {
  if (rate === null) return '—'
  const neg = rate.startsWith('-')
  const body = neg ? rate.slice(1) : rate
  const [i = '0', f = ''] = body.split('.')
  const padded = (f + '0000').slice(0, 4)
  const intPct = BigInt(i) * 100n + BigInt(padded.slice(0, 2))
  const fracPct = padded.slice(2, 4)
  return `${neg ? '-' : ''}${intPct}.${fracPct}%`
}

async function loadTab() {
  loadError.value = false
  try {
    if (tab.value === 'analytics') {
      const [dRes, tRes] = await Promise.all([
        fetch(`/api/v1/reports/daily-net?year_month=${encodeURIComponent(yearMonth.value)}`, { cache: 'no-store' }),
        fetch(`/api/v1/reports/trend?end_month=${encodeURIComponent(yearMonth.value)}&months=6`, { cache: 'no-store' }),
      ])
      if (!dRes.ok || !tRes.ok) throw new Error()
      daily.value = await dRes.json()
      trend.value = await tRes.json()
    } else if (tab.value === 'review') {
      const rRes = await fetch(`/api/v1/reports/monthly-review?year_month=${encodeURIComponent(yearMonth.value)}`, { cache: 'no-store' })
      if (!rRes.ok) throw new Error()
      review.value = await rRes.json()
    } else {
      const params = new URLSearchParams({
        kind: statementKind.value,
        first: monthBounds.value.first,
        last: monthBounds.value.last,
        view: statementView.value,
      })
      const sRes = await fetch(`/api/v1/reports/statements?${params.toString()}`, { cache: 'no-store' })
      if (!sRes.ok) throw new Error()
      statement.value = await sRes.json()
    }
  } catch {
    loadError.value = true
  }
}

watch([tab, yearMonth, statementKind, statementView], loadTab)
if (shell) watch(shell.ledgerTick, loadTab)
onMounted(loadTab)

const activeMissingRates = computed(() => {
  if (tab.value === 'analytics') return daily.value?.missing_exchange_rates ?? []
  if (tab.value === 'review') return review.value?.missing_exchange_rates ?? []
  return statement.value?.missing_exchange_rates ?? []
})

function compactCalVal(net: string): string {
  const neg = net.startsWith('-')
  const intPart = (neg ? net.slice(1) : net).split('.')[0] || '0'
  return `${neg ? '-' : '+'}${intPart}`
}

function dayClass(net: string | null): string {
  if (net === null) return 'miss'
  if (isZero(net)) return 'zero'
  return net.startsWith('-') ? 'neg' : 'pos'
}

const maxTrendFlow = computed(() => {
  let best = '1'
  for (const s of trend.value?.series ?? []) {
    if (s.income && isPositive(s.income) && compareAmount(s.income, best) > 0) best = s.income
    if (s.expenses && isPositive(s.expenses) && compareAmount(s.expenses, best) > 0) best = s.expenses
  }
  return best
})

function barPct(val: string | null): string {
  if (!val || !isPositive(val)) return '4%'
  const top = maxTrendFlow.value
  const vInt = BigInt(val.split('.')[0] || '0')
  const tInt = BigInt(top.split('.')[0] || '1') || 1n
  const pct = Number((vInt * 100n) / tInt)
  return `${Math.min(100, Math.max(6, pct))}%`
}
</script>

<template>
  <section class="reports-page">
    <header class="v5-toolbar">
      <div class="seg-tabs" role="tablist">
        <button type="button" role="tab" :aria-selected="tab === 'analytics'" :class="{ active: tab === 'analytics' }" @click="tab = 'analytics'">日历与趋势</button>
        <button type="button" role="tab" :aria-selected="tab === 'review'" :class="{ active: tab === 'review' }" @click="tab = 'review'">月度复盘</button>
        <button type="button" role="tab" :aria-selected="tab === 'statements'" :class="{ active: tab === 'statements' }" @click="tab = 'statements'">三大财务表</button>
      </div>
      <div class="controls">
        <span class="v5-chip brand">100% 确定性计算 · 零 AI</span>
        <label class="month-pick">月份<input v-model="yearMonth" type="month" aria-label="报表月份" /></label>
      </div>
    </header>

    <aside v-if="activeMissingRates.length" class="warn-banner" role="alert">
      <AlertTriangle :size="17" />
      <span>部分外币缺少有效汇率，已标记为待折算。</span>
      <button type="button" class="secondary-btn" @click="$router.push('/currencies')">去补录汇率</button>
    </aside>

    <aside v-if="loadError" class="panel" role="alert">
      暂时无法生成报表，请检查账本投影状态。
      <button type="button" class="secondary-btn" @click="loadTab">重试</button>
    </aside>

    <!-- TAB 1: Daily Net Calendar + 6-Month Trend -->
    <div v-else-if="tab === 'analytics'" class="v5-grid-2">
      <section v-if="trend" class="panel section-card" aria-label="近 6 月收支与净资产趋势">
        <div class="card-head" style="margin-bottom: 0;">
          <div>
            <h2 class="card-title">近 6 个月收支趋势</h2>
            <p class="card-sub">统一交易日汇率 · 确定性投影</p>
          </div>
          <div class="chart-legend"><span class="c-income">● 收入</span><span class="c-expense">● 支出</span></div>
        </div>
        <div class="bar-chart">
          <div v-for="s in trend.series" :key="s.year_month" class="bar-col">
            <div class="bar-pair">
              <div class="bar-in" :style="{ height: barPct(s.income) }" />
              <div class="bar-out" :style="{ height: barPct(s.expenses) }" />
            </div>
            <span class="bar-lbl">{{ Number(s.year_month.slice(5)) }}月</span>
          </div>
        </div>
        <div class="trend-summary-list">
          <div v-for="s in trend.series" :key="s.year_month" class="acc-row trend-mini-row">
            <span class="ym">{{ s.year_month }}</span>
            <span class="c-income">收 <MoneyText :value="s.income" :currency="trend.operating_currency" /></span>
            <span class="c-expense">支 <MoneyText :value="s.expenses" :currency="trend.operating_currency" /></span>
            <span class="net-col">净资产 <MoneyText :value="s.net_assets" :currency="trend.operating_currency" /></span>
          </div>
        </div>
      </section>

      <section v-if="daily" class="panel section-card" aria-label="每日净收支日历">
        <div class="card-head" style="margin-bottom: 0;">
          <div>
            <h2 class="card-title">{{ daily.year_month }} 每日净收支日历</h2>
            <p class="card-sub">收入正 · 支出负 · 不含转账 · 交易日汇率</p>
          </div>
        </div>
        <div class="cal-grid">
          <div v-for="w in ['一', '二', '三', '四', '五', '六', '日']" :key="w" class="cal-hd">{{ w }}</div>
          <div v-for="n in calendarOffset" :key="'pad-' + n" class="cal-blank" />
          <div v-for="d in daily.days" :key="d.date" class="cal-cell" :class="[dayClass(d.net), { today: d.date === todayIso }]">
            <span class="cal-day">{{ Number(d.date.slice(8, 10)) }}</span>
            <span v-if="d.net === null" class="cal-val">待折算</span>
            <span v-else-if="!isZero(d.net)" class="cal-val">{{ prefs.hidden ? '••••' : compactCalVal(d.net) }}</span>
            <span v-else class="cal-val c-muted">·</span>
          </div>
        </div>
      </section>
    </div>

    <!-- TAB 2: Deterministic Monthly Review (Zero AI) -->
    <template v-else-if="tab === 'review' && review">
      <div class="kpis">
        <article class="panel">
          <div class="kpi-label"><span>本月收入</span><span class="v5-chip income">环比 {{ formatRatePct(review.income_mom_rate) }}</span></div>
          <div class="kpi-val c-income"><MoneyText :value="review.income" :currency="review.operating_currency" /></div>
        </article>
        <article class="panel">
          <div class="kpi-label"><span>本月支出</span><span class="v5-chip expense">环比 {{ formatRatePct(review.expense_mom_rate) }}</span></div>
          <div class="kpi-val c-expense"><MoneyText :value="review.expenses" :currency="review.operating_currency" /></div>
        </article>
        <article class="panel">
          <div class="kpi-label"><span>本月结余</span></div>
          <div class="kpi-val c-transfer"><MoneyText :value="review.savings" :currency="review.operating_currency" /></div>
        </article>
        <article class="panel">
          <div class="kpi-label"><span>储蓄率</span><span class="v5-chip brand">确定性</span></div>
          <div class="kpi-val c-brand">{{ prefs.hidden ? '••••••' : formatRatePct(review.savings_rate) }}</div>
        </article>
      </div>

      <div class="v5-grid-2-eq">
        <section class="panel section-card">
          <h2 class="card-title">支出分类 Top 5</h2>
          <p v-if="!review.top_categories.length" class="muted">本月暂无支出记录。</p>
          <div v-else>
            <div v-for="c in review.top_categories" :key="c.account" class="acc-row">
              <span><strong>{{ c.alias }}</strong> <small class="c-muted">{{ formatRatePct(c.share) }}</small></span>
              <strong class="c-expense inline-money"><MoneyText :value="c.amount" :currency="review.operating_currency" /></strong>
            </div>
          </div>
        </section>

        <section class="panel section-card">
          <h2 class="card-title">高频消费商户 Top 5</h2>
          <p v-if="!review.top_payees.length" class="muted">本月暂无带商户记录的支出。</p>
          <div v-else>
            <div v-for="p in review.top_payees" :key="p.payee" class="acc-row">
              <span><strong>{{ p.payee }}</strong> <small class="c-muted">{{ p.count }} 笔</small></span>
              <strong class="inline-money"><MoneyText :value="p.amount" :currency="review.operating_currency" /></strong>
            </div>
          </div>
        </section>
      </div>
    </template>

    <!-- TAB 3: Three Financial Statements -->
    <template v-else-if="tab === 'statements' && statement">
      <div class="stmt-bar">
        <div class="seg-tabs" role="tablist" aria-label="财务报表类型">
          <button type="button" role="tab" :aria-selected="statementKind === 'balance_sheet'" :class="{ active: statementKind === 'balance_sheet' }" @click="statementKind = 'balance_sheet'">资产负债表</button>
          <button type="button" role="tab" :aria-selected="statementKind === 'income_statement'" :class="{ active: statementKind === 'income_statement' }" @click="statementKind = 'income_statement'">损益表</button>
          <button type="button" role="tab" :aria-selected="statementKind === 'trial_balance'" :class="{ active: statementKind === 'trial_balance' }" @click="statementKind = 'trial_balance'">试算平衡表</button>
        </div>
        <div class="seg-tabs" role="group" aria-label="币种视图">
          <button type="button" :class="{ active: statementView === 'converted' }" @click="statementView = 'converted'">折算主币种 ({{ statement.operating_currency }})</button>
          <button type="button" :class="{ active: statementView === 'original' }" @click="statementView = 'original'">原币种分列</button>
        </div>
      </div>

      <section v-for="sec in statement.sections" :key="sec.key" class="panel stmt-card">
        <header class="sec-head">
          <h2 class="card-title">{{ sec.label }}</h2>
          <strong class="inline-money">
            <MoneyText v-if="statementView === 'converted'" :value="sec.converted_total" :currency="statement.operating_currency" />
            <div v-else class="orig-totals">
              <MoneyText v-for="(v, c) in sec.original_totals" :key="c" :value="v" :currency="c" />
            </div>
          </strong>
        </header>
        <p v-if="!sec.rows.length" class="muted" style="padding: 12px 16px;">无科目发生额。</p>
        <ul v-else class="stmt-rows">
          <li v-for="row in sec.rows" :key="row.account">
            <button type="button" class="stmt-row-btn" @click="inspectingAccount = row.account">
              <span class="acc-col">
                <strong>{{ row.alias }}</strong>
                <small class="mono">{{ row.account }}</small>
              </span>
              <span class="val-col inline-money">
                <MoneyText v-if="statementView === 'converted'" :value="row.converted" :currency="statement.operating_currency" />
                <template v-else>
                  <MoneyText v-for="(v, c) in row.balances" :key="c" :value="v" :currency="c" />
                </template>
                <ChevronRight :size="15" class="c-muted" />
              </span>
            </button>
          </li>
        </ul>
      </section>

      <section v-if="statementKind === 'trial_balance' && statementView === 'converted'" class="panel fx-diff-row">
        <strong>外币折算差额（不同时点流量/存量汇率差异）</strong>
        <strong class="inline-money"><MoneyText :value="statement.fx_translation_diff" :currency="statement.operating_currency" /></strong>
      </section>
    </template>

    <AccountLedgerDrawer
      :account="inspectingAccount"
      :first="monthBounds.first"
      :last="monthBounds.last"
      @close="inspectingAccount = null"
    />
  </section>
</template>

<style scoped>
.reports-page { display: grid; gap: 18px; }
.controls, .stmt-bar, .sec-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.month-pick { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--muted); }
.month-pick input { min-height: 38px; border: 1px solid var(--line); background: var(--subtle); color: var(--ink); padding: 4px 9px; border-radius: var(--radius-md); font-size: 13px; }
.warn-banner { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 11px 14px; border-radius: var(--radius-md); background: var(--warn-soft); color: var(--warn); font-size: 13px; }
.section-card { display: grid; gap: 14px; align-content: start; }
.chart-legend { display: flex; gap: 10px; font-size: 12px; font-weight: 600; }
.bar-chart { display: flex; align-items: flex-end; justify-content: space-between; gap: 10px; height: 152px; padding-top: 10px; }
.bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; gap: 6px; height: 100%; }
.bar-pair { display: flex; align-items: flex-end; justify-content: center; gap: 4px; height: 116px; width: 100%; }
.bar-in { width: 16px; border-radius: 6px 6px 0 0; background: var(--income); opacity: .82; }
.bar-out { width: 16px; border-radius: 6px 6px 0 0; background: var(--expense); opacity: .84; }
.bar-lbl { font-size: 11.5px; color: var(--muted-2); }
.trend-summary-list { border-top: 1px solid var(--line); padding-top: 6px; }
.trend-mini-row { padding: 7px 0; font-size: 12px; flex-wrap: wrap; }
.trend-mini-row :deep(.money), .inline-money :deep(.money) { display: inline; font-size: inherit; margin: 0; color: inherit; }
.ym { font-weight: 600; color: var(--muted); }
.net-col { color: var(--ink); font-weight: 600; }
.cal-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 5px; }
.cal-hd { text-align: center; font-size: 11px; color: var(--muted-2); font-weight: 600; padding-bottom: 3px; }
.cal-blank { min-height: 48px; }
.cal-cell { padding: 6px 4px; border-radius: 7px; border: 1px solid transparent; background: var(--subtle); min-height: 48px; display: grid; align-content: space-between; text-align: center; }
.cal-cell.pos { background: var(--income-soft); }
.cal-cell.neg { background: rgba(223, 98, 92, 0.15); }
.cal-cell.miss { background: var(--warn-soft); }
.cal-cell.today { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.cal-day { font-size: 11.5px; color: var(--ink); font-weight: 600; }
.cal-val { font-size: 10px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.cal-cell.pos .cal-val { color: var(--income); }
.cal-cell.neg .cal-val { color: var(--expense); }
.cal-cell.miss .cal-val { color: var(--warn); }
.stmt-card { padding: 0; overflow: hidden; box-shadow: var(--shadow-sm); }
.sec-head { padding: 12px 16px; background: var(--subtle); border-bottom: 1px solid var(--line); }
.stmt-rows li { border-top: 1px solid var(--line); }
.stmt-rows li:first-child { border-top: none; }
.stmt-row-btn { width: 100%; justify-content: space-between; text-align: left; color: var(--ink); font-weight: 400; padding: 10px 16px; border-radius: 0; }
.stmt-row-btn:hover { background: var(--hover); }
.acc-col strong { font-size: 13.5px; font-weight: 600; }
.acc-col small { display: block; margin-left: 0; font-size: 11.5px; color: var(--muted-2); }
.val-col { display: flex; align-items: center; gap: 6px; white-space: nowrap; font-weight: 700; font-size: 13.5px; }
.orig-totals { display: flex; gap: 10px; flex-wrap: wrap; }
.fx-diff-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 14px 18px; font-size: 13.5px; }
@media(max-width:767px) {
  .reports-page .v5-toolbar { align-items:stretch; }
  .reports-page .seg-tabs { width:100%; }
  .reports-page .seg-tabs button { flex:1; }
  .month-pick input { font-size:16px; min-height:44px; }
  .cal-grid { gap:3px; }
  .cal-cell { min-height:46px; padding:5px 2px; border-radius:6px; }
  .cal-day { font-size:11px; }
  .cal-val { font-size:9.5px; }
  .stmt-row-btn { padding:11px 12px; gap:8px; }
  .val-col { font-size:13px; }
}
</style>
