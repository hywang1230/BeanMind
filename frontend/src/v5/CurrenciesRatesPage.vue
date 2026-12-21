<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { Globe, Plus, RefreshCw, Trash2 } from 'lucide-vue-next'
import { isPositive } from '../utils/decimal'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import { SHELL_KEY } from './shell'
import { useOperation } from './useOperation'

type CurrencyItem = {
  code: string
  precision: number
  display_name: string
  symbol: string
  is_enabled: boolean
  sort_order: number
  is_operating: boolean
  in_use: boolean
}

type RateItem = {
  id: number
  price_date: string
  base_currency: string
  quote_currency: string
  rate: string
  source_file: string
}

const emit = defineEmits<{ lock: [locked: boolean] }>()
const shell = inject(SHELL_KEY, null)
const { phase, errorCode, reset, submit, check, checking } = useOperation()

const tab = ref<'currencies' | 'rates'>('currencies')
const operatingCurrency = ref('CNY')
const currencies = ref<CurrencyItem[]>([])
const rates = ref<RateItem[]>([])
const loadError = ref(false)
const notice = ref('')
const actionError = ref('')

// New currency form
const newCode = ref('')
const newPrecision = ref(2)
const newName = ref('')
const newSymbol = ref('')

// New manual rate form
const today = new Date()
const todayIso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
const syncMonth = ref(todayIso.slice(0, 7))
const rateDate = ref(todayIso)
const rateBase = ref('')
const rateQuote = ref('CNY')
const rateVal = ref('')

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
watch(locked, val => emit('lock', val), { flush: 'sync' })

const currencyOptions = computed<SelectOption[]>(() =>
  currencies.value.map(c => ({
    value: c.code,
    label: c.code,
    hint: c.display_name,
    keywords: `${c.code} ${c.display_name} ${c.symbol} ${c.precision}`,
  })),
)
const rateBaseOptions = computed(() => currencyOptions.value.filter(option => option.value !== rateQuote.value))

watch(rateQuote, quote => {
  if (rateBase.value === quote) {
    rateBase.value = currencies.value.find(c => c.code !== quote)?.code ?? ''
  }
})

async function load() {
  loadError.value = false
  try {
    const [cRes, rRes] = await Promise.all([
      fetch('/api/v1/currencies', { cache: 'no-store' }),
      fetch('/api/v1/exchange-rates', { cache: 'no-store' }),
    ])
    if (!cRes.ok || !rRes.ok) throw new Error()
    const cData = await cRes.json()
    const rData = await rRes.json()
    operatingCurrency.value = cData.operating_currency
    currencies.value = cData.currencies
    rates.value = rData.rates
    rateQuote.value = cData.operating_currency
    if (!rateBase.value) {
      rateBase.value = cData.currencies.find((c: CurrencyItem) => c.code !== cData.operating_currency)?.code ?? ''
    }
  } catch {
    loadError.value = true
  }
}

watch(phase, state => {
  if (state === 'completed') {
    notice.value = '已更新币种与汇率账本'
    actionError.value = ''
    newCode.value = ''
    newName.value = ''
    newSymbol.value = ''
    rateVal.value = ''
    reset()
    load()
    if (shell) shell.ledgerTick.value += 1
  } else if (state === 'failed') {
    if (errorCode.value === 'CURRENCY_IN_USE') {
      actionError.value = '该币种已被交易、账户或汇率引用，无法停用或删除。'
    } else if (errorCode.value === 'SAFE_FX_UNAVAILABLE') {
      actionError.value = '当前无法获取外汇局挂牌价，请稍后重试或手工录入。'
    } else {
      actionError.value = `操作未完成（${errorCode.value || '请检查输入'}）。`
    }
  }
})

if (shell) watch(shell.ledgerTick, load)
onMounted(load)

function addCurrency() {
  if (locked.value || !newCode.value.trim() || !newName.value.trim() || !newSymbol.value.trim()) return
  actionError.value = ''
  notice.value = ''
  submit('/api/v1/currencies', {
    code: newCode.value.trim().toUpperCase(),
    precision: Number(newPrecision.value),
    display_name: newName.value.trim(),
    symbol: newSymbol.value.trim(),
  })
}

async function toggleEnabled(c: CurrencyItem) {
  actionError.value = ''
  notice.value = ''
  const res = await fetch(`/api/v1/currencies/${encodeURIComponent(c.code)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ is_enabled: !c.is_enabled }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    actionError.value = err.code === 'CURRENCY_IN_USE'
      ? `币种 ${c.code} 正在使用中，受引用保护无法停用。`
      : '更新币种状态失败。'
    return
  }
  notice.value = `已更新 ${c.code} 显示状态`
  await load()
}

function removeCurrency(code: string) {
  if (locked.value) return
  actionError.value = ''
  notice.value = ''
  submit(`/api/v1/currencies/${encodeURIComponent(code)}`, {}, { method: 'DELETE' })
}

function saveRate() {
  if (locked.value || !rateBase.value || !rateQuote.value || !isPositive(rateVal.value)) return
  actionError.value = ''
  notice.value = ''
  submit('/api/v1/exchange-rates', {
    price_date: rateDate.value,
    base_currency: rateBase.value,
    quote_currency: rateQuote.value,
    rate: rateVal.value.trim(),
  })
}

function removeRate(id: number) {
  if (locked.value) return
  actionError.value = ''
  notice.value = ''
  submit(`/api/v1/exchange-rates/${id}`, {}, { method: 'DELETE' })
}

function triggerSafeSync() {
  if (locked.value) return
  actionError.value = ''
  notice.value = ''
  submit('/api/v1/exchange-rates/safe-sync', { year_month: syncMonth.value })
}
</script>

<template>
  <section class="fx-page">
    <header class="v5-toolbar">
      <p class="v5-subline">Beancount 唯一权威定义（meta/commodities.bean）· 外网拉取不持写锁 · 零 1:1 静默折算</p>
      <div class="seg-tabs" role="tablist">
        <button type="button" role="tab" :aria-selected="tab === 'currencies'" :class="{ active: tab === 'currencies' }" @click="tab = 'currencies'">币种目录</button>
        <button type="button" role="tab" :aria-selected="tab === 'rates'" :class="{ active: tab === 'rates' }" @click="tab = 'rates'">汇率历史</button>
      </div>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <aside v-if="actionError" class="warn-box" role="alert">{{ actionError }}</aside>
    <aside v-if="phase === 'unconfirmed'" class="warn-box" role="alert">
      <span>提交结果未确认，请勿重复提交。</span>
      <button type="button" :disabled="checking" @click="check">核对提交结果</button>
    </aside>
    <aside v-if="loadError" class="panel" role="alert">
      暂时无法读取币种与汇率，请检查账本投影。
      <button type="button" @click="load">重试</button>
    </aside>

    <!-- Currencies Tab -->
    <template v-else-if="tab === 'currencies'">
      <section class="panel list-panel">
        <h2>已定义币种（主币种：{{ operatingCurrency }}）</h2>
        <ul class="curr-list">
          <li v-for="c in currencies" :key="c.code">
            <div class="curr-info">
              <strong>{{ c.code }} · {{ c.display_name }} ({{ c.symbol }})</strong>
              <small>计算精度 {{ c.precision }} 位</small>
              <span v-if="c.is_operating" class="badge primary-badge">主币种</span>
              <span v-if="c.in_use" class="badge">使用中</span>
              <span v-if="!c.is_enabled" class="badge">已停用</span>
            </div>
            <div class="curr-actions">
              <button v-if="!c.is_operating" type="button" :disabled="locked" @click="toggleEnabled(c)">
                {{ c.is_enabled ? '停用' : '启用' }}
              </button>
              <button
                v-if="!c.is_operating"
                type="button"
                class="del-btn"
                :aria-label="'删除币种' + c.code"
                :disabled="locked"
                @click="removeCurrency(c.code)"
              >
                <Trash2 :size="15" />
              </button>
            </div>
          </li>
        </ul>
      </section>

      <form class="panel form-panel" @submit.prevent="addCurrency">
        <h2><Plus :size="18" />新增币种</h2>
        <fieldset :disabled="locked" class="grid-4">
          <label class="field"><span>币种代码</span><input v-model="newCode" placeholder="如 USD" maxlength="12" aria-label="币种代码" required /></label>
          <label class="field"><span>中文名称</span><input v-model="newName" placeholder="如 美元" maxlength="40" aria-label="币种中文名" required /></label>
          <label class="field"><span>货币符号</span><input v-model="newSymbol" placeholder="如 $" maxlength="8" aria-label="货币符号" required /></label>
          <label class="field"><span>小数精度</span><input v-model.number="newPrecision" type="number" min="0" max="8" aria-label="小数精度" required /></label>
        </fieldset>
        <button type="submit" class="primary" :disabled="locked || !newCode.trim() || !newName.trim() || !newSymbol.trim()">添加币种</button>
      </form>
    </template>

    <!-- Rates Tab -->
    <template v-else>
      <section class="panel safe-panel">
        <div>
          <h2><Globe :size="18" />外汇局（SAFE）中间价</h2>
          <p class="muted">按所选月份首个挂牌日抓取并换算为对 {{ operatingCurrency }} 汇率（网络抓取不持写锁）。</p>
        </div>
        <div class="safe-controls">
          <input v-model="syncMonth" type="month" aria-label="同步月份" />
          <button type="button" class="primary" :disabled="locked" @click="triggerSafeSync">
            <RefreshCw :size="15" />一键生成本月（外汇局）
          </button>
        </div>
      </section>

      <form class="panel form-panel" @submit.prevent="saveRate">
        <h2>手工录入 / 更新汇率</h2>
        <fieldset :disabled="locked" class="grid-4">
          <label class="field"><span>生效日期</span><input v-model="rateDate" type="date" aria-label="汇率日期" required /></label>
          <div class="field"><span>外币 (Base)</span>
            <AppleSelect
              v-model="rateBase"
              aria-label="外币代码"
              placeholder="选择外币"
              :options="rateBaseOptions"
              :searchable="false"
              :disabled="locked"
            />
          </div>
          <div class="field"><span>计价币种 (Quote)</span>
            <AppleSelect
              v-model="rateQuote"
              aria-label="计价币种"
              placeholder="选择计价币种"
              :options="currencyOptions"
              :searchable="false"
              :disabled="locked"
            />
          </div>
          <label class="field"><span>1 外币 = 多少计价币</span><input v-model="rateVal" inputmode="decimal" placeholder="如 7.25" aria-label="汇率数值" required /></label>
        </fieldset>
        <button type="submit" class="primary" :disabled="locked || !rateBase || !isPositive(rateVal)">保存汇率</button>
      </form>

      <section class="panel list-panel">
        <h2>汇率历史记录</h2>
        <p v-if="!rates.length" class="muted">暂无汇率记录。</p>
        <ul v-else class="curr-list">
          <li v-for="r in rates" :key="r.id">
            <div class="curr-info">
              <strong>{{ r.price_date }} · 1 {{ r.base_currency }} = {{ r.rate }} {{ r.quote_currency }}</strong>
              <small>{{ r.source_file }}</small>
            </div>
            <button type="button" class="del-btn" :aria-label="`删除汇率 ${r.price_date} ${r.base_currency}`" :disabled="locked" @click="removeRate(r.id)">
              <Trash2 :size="15" />
            </button>
          </li>
        </ul>
      </section>
    </template>
  </section>
</template>

<style scoped>
.fx-page { max-width:1140px; display:grid; gap:18px; }
.page-head, .safe-panel, .safe-controls, .curr-actions { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }
.page-head h1 { margin:4px 0 0; }
.tabs { display:flex; gap:6px; background:var(--surface); padding:4px; border:1px solid var(--line); border-radius:12px; }
.tabs button { min-height:36px; border-radius:9px; color:var(--muted); font-size:14px; }
.tabs button.active { background:var(--soft); color:var(--accent); }
.warn-box { padding:12px 14px; border-radius:var(--radius-md); background:var(--warn-soft); color:var(--warn); font-size:13px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.list-panel, .form-panel { display:grid; gap:14px; }
.list-panel h2, .form-panel h2, .safe-panel h2 { margin:0; font-size:16px; }
.curr-list li { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:13px 0; border-top:1px solid var(--line); }
.curr-list li:first-child { border-top:none; }
.curr-info { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
.curr-info small { margin-left:0; font-size:12px; color:var(--muted); }
.badge { padding:2px 8px; border-radius:999px; font-size:12px; background:var(--bg); border:1px solid var(--line); color:var(--muted); }
.primary-badge { background:var(--soft); color:var(--accent); border-color:var(--accent); }
.del-btn { color:var(--expense); min-width:38px; }
.grid-4 { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; }
.field { display:grid; gap:5px; font-size:13px; color:var(--muted); min-width:0; }
.field input, .safe-controls input { min-height:40px; border:1px solid var(--line); background:var(--subtle); color:var(--ink); padding:6px 10px; border-radius:9px; font-size:14px; width:100%; }
.safe-controls input { width:auto; }
.form-panel .primary { justify-self:start; }
.muted { color:var(--muted); font-size:13px; margin:4px 0 0; }
@media(max-width:767px) {
  .fx-page .v5-toolbar { align-items:stretch; }
  .fx-page .seg-tabs { width:100%; }
  .fx-page .seg-tabs button { flex:1; }
  .grid-4 { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .curr-list li { align-items:flex-start; }
  .curr-info { flex:1; min-width:0; gap:5px; }
  .curr-info strong { font-size:13.5px; overflow-wrap:anywhere; }
  .curr-info small { flex-basis:100%; }
  .curr-actions { flex:none; flex-wrap:nowrap; gap:6px; }
  .curr-actions button { white-space:nowrap; min-height:36px; padding:0 9px; }
  .curr-actions .del-btn { width:36px; min-width:36px; min-height:36px; padding:0; }
  .field input, .safe-controls input { min-height:44px; font-size:16px; }
  .safe-controls { width:100%; display:grid; grid-template-columns:minmax(0,1fr); gap:8px; }
  .safe-controls > * { width:100%; }
  .safe-controls button { min-height:44px; justify-content:center; }
  .form-panel .primary { justify-self:stretch; min-height:44px; }
}
</style>
