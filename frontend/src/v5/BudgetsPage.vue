<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { AlertTriangle, Copy, Plus, Trash2 } from 'lucide-vue-next'
import { isPositive } from '../utils/decimal'
import type { Account, AccountList } from './accounts'
import MoneyText from './MoneyText.vue'
import { SHELL_KEY } from './shell'

type BudgetItemView = {
  id: string
  name: string
  account_patterns: string[]
  amount: string
  display_order: number
  spent: string | null
  remaining: string | null
  percent: string | null
  daily_available: string | null
  status: string
}

type MonthlyBudget = {
  year_month: string
  currency: string
  updated_at: string | null
  total_amount: string | null
  spent: string | null
  remaining: string | null
  percent: string | null
  daily_available: string | null
  status: string
  items: BudgetItemView[]
  missing_exchange_rates: { date: string; currency: string; amount: string }[]
}

type DraftItem = { id?: string; name: string; account_patterns: string[]; amount: string }

const shell = inject(SHELL_KEY, null)
const now = new Date()
const yearMonth = ref(shell?.activeMonth.value || `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`)
if (shell) {
  watch(shell.activeMonth, val => { if (val && val !== yearMonth.value) yearMonth.value = val })
}
const budget = ref<MonthlyBudget | null>(null)
const expenseAccounts = ref<Account[]>([])
const loading = ref(false)
const loadError = ref(false)

const editing = ref(false)
const draftTotal = ref('')
const draftItems = ref<DraftItem[]>([])
const saving = ref(false)
const formError = ref('')
const notice = ref('')
const copyOverwrite = ref(false)

const aliasMap = computed(() => new Map(expenseAccounts.value.map(a => [a.name, a.alias])))

function percentWidth(pct: string | null): string {
  if (!pct) return '0%'
  const clean = pct.replace(/[^0-9.]/g, '')
  const intPart = Number.parseInt(clean.split('.')[0] || '0', 10)
  return `${Math.min(100, Math.max(0, intPart))}%`
}

async function load() {
  loading.value = true
  loadError.value = false
  formError.value = ''
  try {
    const [bRes, aRes] = await Promise.all([
      fetch(`/api/v1/budgets/${encodeURIComponent(yearMonth.value)}`, { cache: 'no-store' }),
      fetch(`/api/v1/accounts?day=${encodeURIComponent(yearMonth.value)}-01`, { cache: 'no-store' }),
    ])
    if (!bRes.ok) throw new Error()
    budget.value = await bRes.json()
    if (aRes.ok) {
      const aData: AccountList = await aRes.json()
      expenseAccounts.value = aData.accounts.filter(a => a.name.startsWith('Expenses:'))
    }
  } catch {
    loadError.value = true
  } finally {
    loading.value = false
  }
}

watch(yearMonth, () => { editing.value = false; notice.value = ''; load() })
if (shell) watch(shell.ledgerTick, () => load())
onMounted(load)

function startEdit() {
  if (!budget.value) return
  draftTotal.value = budget.value.total_amount ?? ''
  draftItems.value = budget.value.items.map(item => ({
    id: item.id,
    name: item.name,
    account_patterns: [...item.account_patterns],
    amount: item.amount,
  }))
  formError.value = ''
  notice.value = ''
  editing.value = true
}

function addItem() {
  draftItems.value.push({ name: '', account_patterns: [], amount: '' })
}
function removeItem(idx: number) {
  draftItems.value.splice(idx, 1)
}
function togglePattern(item: DraftItem, acctName: string) {
  const idx = item.account_patterns.indexOf(acctName)
  if (idx >= 0) item.account_patterns.splice(idx, 1)
  else item.account_patterns.push(acctName)
}

async function saveBudget() {
  if (saving.value) return
  formError.value = ''
  if (draftTotal.value.trim() && !isPositive(draftTotal.value.trim())) {
    formError.value = '月度总预算须为正数或留空'
    return
  }
  for (const item of draftItems.value) {
    if (!item.name.trim() || !item.account_patterns.length || !isPositive(item.amount.trim())) {
      formError.value = '每项分类预算须填写名称、正数金额并至少勾选一个支出科目'
      return
    }
  }
  saving.value = true
  try {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (budget.value?.updated_at) headers['If-Match'] = `"${budget.value.updated_at}"`
    const res = await fetch(`/api/v1/budgets/${encodeURIComponent(yearMonth.value)}`, {
      method: 'PUT',
      headers,
      body: JSON.stringify({
        total_amount: draftTotal.value.trim() || null,
        items: draftItems.value.map((it, idx) => ({
          ...(it.id ? { id: it.id } : {}),
          name: it.name.trim(),
          account_patterns: it.account_patterns,
          amount: it.amount.trim(),
          display_order: idx,
        })),
      }),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({}))
      if (err.code === 'OVERLAPPING_BUDGET_PATTERN') {
        formError.value = `预算科目范围重叠：${err.details?.first ?? ''} 与 ${err.details?.second ?? ''}，请调整后再保存。`
      } else if (err.code === 'OPTIMISTIC_LOCK_CONFLICT') {
        formError.value = '预算已在其他页面修改，请刷新后再编辑。'
      } else {
        formError.value = '保存预算失败，请检查金额与科目配置。'
      }
      return
    }
    budget.value = await res.json()
    editing.value = false
    notice.value = '已保存本月预算'
  } finally {
    saving.value = false
  }
}

async function copyPrevious() {
  formError.value = ''
  notice.value = ''
  const res = await fetch(`/api/v1/budgets/${encodeURIComponent(yearMonth.value)}/copy-previous`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ overwrite: copyOverwrite.value }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    if (err.code === 'BUDGET_ALREADY_EXISTS') {
      formError.value = '本月已有预算，请勾选「覆盖已有预算」后再沿用上月。'
    } else if (err.code === 'PREVIOUS_BUDGET_EMPTY') {
      formError.value = '上月未配置预算，无法沿用。'
    } else {
      formError.value = '沿用上月预算失败。'
    }
    return
  }
  budget.value = await res.json()
  notice.value = '已沿用上月预算'
}
</script>

<template>
  <section class="budgets-page">
    <header class="v5-toolbar">
      <p class="v5-subline">严格按交易日汇率折算（与消费统计同口径）· 多账户范围防重叠</p>
      <div class="head-controls">
        <label class="month-pick">月份<input v-model="yearMonth" type="month" aria-label="预算月份" /></label>
        <button v-if="!editing && budget" type="button" class="secondary-btn" @click="copyPrevious"><Copy :size="14" />沿用上月预算</button>
        <button v-if="!editing && budget" type="button" class="primary" @click="startEdit">编辑预算</button>
      </div>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <aside v-if="formError && !editing" class="warn-banner" role="alert">{{ formError }}</aside>
    <aside v-if="loadError" class="panel" role="alert">
      暂时无法读取预算，请检查账本投影。
      <button type="button" @click="load">重试</button>
    </aside>
    <p v-else-if="loading && !budget" class="muted">正在加载预算…</p>

    <template v-else-if="budget">
      <aside v-if="budget.missing_exchange_rates.length" class="warn-banner" role="alert">
        <AlertTriangle :size="18" />
        <span>
          部分外币支出缺少交易日汇率，未按 1:1 估算：
          <strong v-for="m in budget.missing_exchange_rates" :key="m.date + m.currency">{{ m.date }} {{ m.currency }} </strong>
        </span>
        <button type="button" @click="$router.push('/currencies')">去补录汇率</button>
      </aside>

      <!-- Total budget card -->
      <section class="panel total-card">
        <header class="card-head" style="margin-bottom: 0;">
          <div>
            <h2 class="card-title">{{ budget.year_month }} 月度总预算</h2>
            <p class="card-sub">退款自动冲减已花 · 外币按交易日折算</p>
          </div>
          <span class="v5-chip" :class="budget.status === 'over' ? 'expense' : budget.status === 'warning' || budget.status === 'incomplete' ? 'warn' : budget.status === 'unset' ? '' : 'brand'">
            {{
              budget.status === 'over' ? '已超支'
                : budget.status === 'warning' ? '接近上限'
                  : budget.status === 'incomplete' ? '缺汇率待折算'
                    : budget.status === 'unset' ? '未设总额' : '正常'
            }}
          </span>
        </header>

        <div class="summary-grid">
          <div><small>本月预算</small><MoneyText :value="budget.total_amount" :currency="budget.currency" /></div>
          <div class="c-expense"><small>实际已花</small><MoneyText :value="budget.spent" :currency="budget.currency" /></div>
          <div class="c-income"><small>剩余预算</small><MoneyText :value="budget.remaining" :currency="budget.currency" /></div>
          <div class="c-transfer"><small>今日可用</small><MoneyText :value="budget.daily_available" :currency="budget.currency" /></div>
        </div>

        <div v-if="budget.total_amount" class="progress-track" style="height: 10px;">
          <div class="progress-fill" :class="budget.status" :style="{ width: percentWidth(budget.percent) }" />
        </div>
        <div class="copy-bar">
          <span class="muted">{{ budget.percent ? `已执行 ${budget.percent}%` : '尚未配置月度总预算' }}</span>
          <label v-if="!editing" class="check-label"><input v-model="copyOverwrite" type="checkbox" />沿用上月时覆盖已有预算</label>
        </div>
      </section>

      <!-- Editor -->
      <form v-if="editing" class="panel edit-card" @submit.prevent="saveBudget">
        <h2>编辑 {{ yearMonth }} 预算</h2>
        <label class="field">
          <span>月度总预算 ({{ budget.currency }}，选填)</span>
          <input v-model="draftTotal" type="text" inputmode="decimal" placeholder="如：8000.00" aria-label="月度总预算金额" />
        </label>

        <div class="items-head">
          <h3>多账户组合分类预算</h3>
          <button type="button" @click="addItem"><Plus :size="16" />添加分类预算</button>
        </div>

        <div v-for="(item, idx) in draftItems" :key="idx" class="draft-item">
          <div class="row-2">
            <label class="field">
              <span>预算项名称</span>
              <input v-model="item.name" type="text" maxlength="60" placeholder="如：餐饮与交通" :aria-label="`预算项名称 ${idx + 1}`" required />
            </label>
            <label class="field">
              <span>预算额度 ({{ budget.currency }})</span>
              <input v-model="item.amount" type="text" inputmode="decimal" placeholder="1500.00" :aria-label="`预算额度 ${idx + 1}`" required />
            </label>
          </div>
          <div class="pattern-picker">
            <span class="picker-label">覆盖支出科目（支持多选，不可与其他项重叠）：</span>
            <div class="pattern-chips">
              <label v-for="acc in expenseAccounts" :key="acc.name" class="pattern-chip" :class="{ picked: item.account_patterns.includes(acc.name) }">
                <input
                  type="checkbox"
                  :checked="item.account_patterns.includes(acc.name)"
                  @change="togglePattern(item, acc.name)"
                />
                {{ acc.alias }}
              </label>
            </div>
          </div>
          <button type="button" class="del-item" @click="removeItem(idx)"><Trash2 :size="14" />移除该项</button>
        </div>

        <aside v-if="formError" class="warn-banner" role="alert">{{ formError }}</aside>
        <footer class="edit-foot">
          <button type="button" :disabled="saving" @click="editing = false">取消</button>
          <button type="submit" class="primary" :disabled="saving">{{ saving ? '保存中…' : '保存预算' }}</button>
        </footer>
      </form>

      <!-- Category items view -->
      <section v-else class="v5-grid-2-eq">
        <article v-for="item in budget.items" :key="item.id" class="panel item-card">
          <header class="card-head" style="margin-bottom: 0;">
            <strong class="card-title">{{ item.name }}</strong>
            <span class="v5-chip" :class="item.status === 'over' ? 'expense' : item.status === 'warning' ? 'warn' : 'brand'">
              {{ item.percent ? item.percent + '%' : '待折算' }}
            </span>
          </header>
          <p class="patterns-line mono">
            <span v-for="p in item.account_patterns" :key="p" class="v5-chip">{{ aliasMap.get(p) || p }}</span>
          </p>
          <div class="progress-track">
            <div class="progress-fill" :class="item.status" :style="{ width: percentWidth(item.percent) }" />
          </div>
          <div class="item-nums">
            <span>已花 <strong><MoneyText :value="item.spent" :currency="budget.currency" /></strong></span>
            <span>上限 <MoneyText :value="item.amount" :currency="budget.currency" /></span>
          </div>
        </article>
        <p v-if="!budget.items.length" class="panel muted" style="grid-column: 1 / -1;">本月尚未添加分类组合预算，点击右上角「编辑预算」开始配置。</p>
      </section>
    </template>
  </section>
</template>

<style scoped>
.budgets-page { display: grid; gap: 18px; }
.head-controls, .items-head, .edit-foot, .copy-bar, .item-nums { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.month-pick { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--muted); }
.month-pick input { min-height: 38px; border: 1px solid var(--line); background: var(--subtle); color: var(--ink); padding: 4px 9px; border-radius: var(--radius-md); font-size: 13px; }
.warn-banner { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 12px 14px; border-radius: var(--radius-md); background: var(--warn-soft); color: var(--warn); font-size: 13px; }
.total-card, .edit-card { display: grid; gap: 18px; }
.total-card { padding: 22px; background: linear-gradient(135deg, var(--surface), var(--subtle)); }
.summary-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.summary-grid > div { padding: 12px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-md); }
.summary-grid small { display: block; font-size: 12px; color: var(--muted); margin-left: 0; }
.summary-grid :deep(.money) { font-size: 20px; margin-top: 4px; }
.check-label { display: flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--muted); }
.item-card { display: grid; gap: 12px; transition: transform .15s, border-color .15s; }
.item-card:hover { transform: translateY(-1px); border-color: var(--line-strong); }
.patterns-line { display: flex; flex-wrap: wrap; gap: 5px; margin: 0; }
.item-nums { font-size: 12.5px; color: var(--muted); }
.item-nums :deep(.money) { display: inline; font-size: 13px; margin: 0; color: var(--ink); }
.field { display: grid; gap: 5px; font-size: 12.5px; color: var(--muted); }
.field input { min-height: 40px; border: 1px solid var(--line); background: var(--surface); color: var(--ink); padding: 6px 10px; border-radius: var(--radius-md); font-size: 13.5px; width: 100%; }
.draft-item { padding: 16px; background: var(--subtle); border: 1px solid var(--line); border-radius: var(--radius-lg); display: grid; gap: 12px; }
.row-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.picker-label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.pattern-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.pattern-chip { display: inline-flex; align-items: center; gap: 5px; padding: 6px 10px; border-radius: var(--radius-md); border: 1px solid var(--line); background: var(--surface); font-size: 12.5px; cursor: pointer; }
.pattern-chip.picked { border-color: var(--accent); background: var(--soft); color: var(--brand-text); font-weight: 600; }
.del-item { justify-self: start; min-height: 32px; font-size: 12.5px; color: var(--expense); }
.muted { color: var(--muted); font-size: 12.5px; margin: 0; }
@media (max-width: 767px) {
  .budgets-page .v5-toolbar { align-items: stretch; }
  .head-controls { width: 100%; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .month-pick { grid-column: 1 / -1; justify-content: space-between; }
  .month-pick input { flex: 1; min-width: 0; font-size: 16px; min-height: 44px; }
  .head-controls > button { width: 100%; min-height: 44px; }
  .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .summary-grid :deep(.money) { font-size: 18px; }
  .field input { font-size: 16px; min-height: 44px; }
  .row-2 { grid-template-columns: 1fr; }
  .del-item { min-height: 44px; }
  .total-card { padding: 18px 16px; }
}
</style>
