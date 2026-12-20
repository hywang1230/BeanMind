<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { BookmarkPlus, Calculator, ChevronDown, ChevronRight, Plus, Trash2, X, Zap } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { evaluateAmountExpression } from '../utils/amountExpression'
import { addAmounts, isPositive, quantizeAmount } from '../utils/decimal'
import type { Account, AccountList } from './accounts'
import AmountKeypad from './AmountKeypad.vue'
import MoneyText from './MoneyText.vue'
import { useOperation } from './useOperation'
import {
  accountSupportsCurrency,
  activeByRoot,
  buildSplitPostings,
  buildTransferPostings,
  impliedRate,
  orderedRecommended,
  splitSum,
  type SplitLeg,
  type Suggestions,
  type TemplateRecord,
  type TxMode,
} from './transactions'

const props = defineProps<{
  open: boolean
  preset?: TemplateRecord | null
  templates: TemplateRecord[]
}>()
const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: [resultId: string | null]
  templateSaved: []
  lock: [locked: boolean]
}>()

const { phase, errorCode, resultId, reset, submit, check, checking } = useOperation()

const localToday = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

const mode = ref<TxMode>('expense')
const day = ref(localToday())
const amountExpr = ref('')
const currency = ref('CNY')
const category = ref('')
const funding = ref('')
const toAccount = ref('')
const targetCurrency = ref('CNY')
const targetAmount = ref('')
const feeAmount = ref('')
const feeAccount = ref('')
const payee = ref('')
const narration = ref('')
const flag = ref<'*' | '!'>('*')
const selectedTags = ref<string[]>([])
const selectedLinks = ref<string[]>([])
const availableLabels = ref<Array<{ kind: 'tag' | 'link'; slug: string; display_name: string }>>([])
const activeTemplateId = ref<string | null>(null)

const showMore = ref(false)
const showKeypadDesktop = ref(false)
const showPayeeMenu = ref(false)
const splitEnabled = ref(false)
const splitLegs = ref<SplitLeg[]>([
  { account: '', amount: '' },
  { account: '', amount: '' },
])

const savingTemplate = ref(false)
const showSaveTemplate = ref(false)
const tplName = ref('')
const tplKeepAmount = ref(true)
const tplPinned = ref(true)
const tplNotice = ref('')

const accountList = ref<AccountList | null>(null)
const sug = ref<Suggestions | null>(null)
const loadError = ref(false)
const inactiveHint = ref('')
const amountInputRef = ref<HTMLInputElement | null>(null)

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
watch(locked, value => emit('lock', value), { flush: 'sync' })

const commodities = computed(() => sug.value?.commodities ?? (accountList.value ? [{ code: accountList.value.currency, precision: 2 }] : [{ code: 'CNY', precision: 2 }]))
const precisionOf = (code: string) => commodities.value.find(c => c.code === code)?.precision ?? 2

const accounts = computed(() => accountList.value?.accounts ?? [])
const activeExpense = computed(() => activeByRoot(accounts.value, ['Expenses']))
const activeIncome = computed(() => activeByRoot(accounts.value, ['Income']))
const activeFunding = computed(() => activeByRoot(accounts.value, ['Assets', 'Liabilities']))
const activeCategories = computed(() => (mode.value === 'income' ? activeIncome.value : activeExpense.value))

const recCategories = computed(() => {
  const names = mode.value === 'income'
    ? (sug.value?.recent_accounts.income.categories ?? [])
    : (sug.value?.recent_accounts.expense.categories ?? [])
  return orderedRecommended(activeCategories.value, names, 6)
})
const recFunding = computed(() => {
  const names = mode.value === 'transfer'
    ? (sug.value?.recent_accounts.transfer.from ?? [])
    : mode.value === 'income'
      ? (sug.value?.recent_accounts.income.funding ?? [])
      : (sug.value?.recent_accounts.expense.funding ?? [])
  return orderedRecommended(activeFunding.value, names, 4)
})
const recToAccounts = computed(() => {
  const names = sug.value?.recent_accounts.transfer.to ?? []
  return orderedRecommended(activeFunding.value.filter(a => a.name !== funding.value), names, 4)
})

const selectedFromObj = computed<Account | undefined>(() => activeFunding.value.find(a => a.name === funding.value))
const selectedToObj = computed<Account | undefined>(() => activeFunding.value.find(a => a.name === toAccount.value))
const isCrossCurrency = computed(() => mode.value === 'transfer' && currency.value !== targetCurrency.value)

const feeAccounts = computed(() =>
  activeExpense.value.filter(a => accountSupportsCurrency(a, currency.value)),
)

const hasExpressionOp = computed(() => /[+-]/.test(amountExpr.value.slice(1)))
const evaluatedAmount = computed(() => {
  if (!amountExpr.value.trim()) return ''
  return evaluateAmountExpression(amountExpr.value, {
    allowNegative: false,
    fractionDigits: precisionOf(currency.value),
  })
})

const totalSplitAmount = computed(() => splitSum(splitLegs.value, precisionOf(currency.value)))
const rateText = computed(() => (isCrossCurrency.value ? impliedRate(evaluatedAmount.value, targetAmount.value) : ''))
const totalDebitText = computed(() => {
  if (!isPositive(evaluatedAmount.value)) return ''
  if (isPositive(feeAmount.value)) {
    return quantizeAmount(addAmounts(evaluatedAmount.value, feeAmount.value), precisionOf(currency.value))
  }
  return evaluatedAmount.value
})

const filteredPayees = computed(() => {
  const list = sug.value?.recent_payees ?? []
  const q = payee.value.trim().toLowerCase()
  if (!q) return list.slice(0, 6)
  return list.filter(item => item.payee.toLowerCase().includes(q)).slice(0, 6)
})

let reqSeq = 0
async function loadAccountsForDay(targetDay: string) {
  if (!targetDay) return
  const id = ++reqSeq
  loadError.value = false
  try {
    const res = await fetch(`/api/v1/accounts?day=${encodeURIComponent(targetDay)}`, { cache: 'no-store' })
    if (!res.ok) throw new Error()
    const data: AccountList = await res.json()
    if (id !== reqSeq) return
    accountList.value = data
    reconcileSelectedAccounts()
  } catch {
    if (id === reqSeq) loadError.value = true
  }
}

async function loadSuggestions() {
  try {
    const res = await fetch('/api/v1/transactions/suggestions', { cache: 'no-store' })
    if (!res.ok) throw new Error()
    sug.value = await res.json()
  } catch {
    loadError.value = true
  }
  fetch('/api/v1/tags', { cache: 'no-store' })
    .then(r => (r.ok ? r.json() : null))
    .then(d => { if (d?.items) availableLabels.value = d.items })
    .catch(() => {})
}

function reconcileSelectedAccounts() {
  const activeSet = new Set(accounts.value.filter(a => a.active).map(a => a.name))
  let dropped = false
  if (category.value && !activeSet.has(category.value)) { category.value = ''; dropped = true }
  if (funding.value && !activeSet.has(funding.value)) { funding.value = ''; dropped = true }
  if (toAccount.value && !activeSet.has(toAccount.value)) { toAccount.value = ''; dropped = true }
  if (feeAccount.value && !activeSet.has(feeAccount.value)) { feeAccount.value = ''; dropped = true }
  for (const leg of splitLegs.value) {
    if (leg.account && !activeSet.has(leg.account)) { leg.account = ''; dropped = true }
  }
  inactiveHint.value = dropped ? '部分已选账户在该日期未启用或已归档，请重新选择。' : ''

  if (!funding.value && recFunding.value.length) funding.value = recFunding.value[0]!.name
  if (mode.value !== 'transfer' && !category.value && recCategories.value.length) {
    category.value = recCategories.value[0]!.name
  }
  if (mode.value === 'transfer' && !toAccount.value && recToAccounts.value.length) {
    toAccount.value = recToAccounts.value[0]!.name
  }
}

function syncCurrenciesFromAccounts() {
  const base = accountList.value?.currency ?? sug.value?.operating_currency ?? 'CNY'
  if (selectedFromObj.value && selectedFromObj.value.currencies.length === 1) {
    currency.value = selectedFromObj.value.currencies[0]!
  } else if (!commodities.value.some(c => c.code === currency.value)) {
    currency.value = base
  }
  if (mode.value === 'transfer') {
    if (selectedToObj.value && selectedToObj.value.currencies.length === 1) {
      targetCurrency.value = selectedToObj.value.currencies[0]!
    } else if (!commodities.value.some(c => c.code === targetCurrency.value)) {
      targetCurrency.value = currency.value
    }
  } else {
    targetCurrency.value = currency.value
  }
}

watch([funding, toAccount, mode], syncCurrenciesFromAccounts)
watch(day, value => { if (props.open && value) loadAccountsForDay(value) })
watch(mode, nextMode => {
  inactiveHint.value = ''
  if (nextMode === 'transfer') {
    splitEnabled.value = false
    if (!toAccount.value && recToAccounts.value.length) toAccount.value = recToAccounts.value[0]!.name
  } else {
    const valid = activeCategories.value.some(a => a.name === category.value)
    if (!valid) category.value = recCategories.value[0]?.name ?? ''
  }
  syncCurrenciesFromAccounts()
})

function resetForm() {
  reset()
  mode.value = 'expense'
  day.value = localToday()
  amountExpr.value = ''
  currency.value = accountList.value?.currency ?? sug.value?.operating_currency ?? 'CNY'
  targetCurrency.value = currency.value
  category.value = ''
  funding.value = ''
  toAccount.value = ''
  targetAmount.value = ''
  feeAmount.value = ''
  feeAccount.value = ''
  payee.value = ''
  narration.value = ''
  flag.value = '*'
  selectedTags.value = []
  selectedLinks.value = []
  activeTemplateId.value = null
  showMore.value = false
  splitEnabled.value = false
  splitLegs.value = [{ account: '', amount: '' }, { account: '', amount: '' }]
  showSaveTemplate.value = false
  tplName.value = ''
  tplNotice.value = ''
  inactiveHint.value = ''
}

function applyTemplate(tpl: TemplateRecord) {
  if (locked.value) return
  activeTemplateId.value = tpl.id
  mode.value = tpl.tx_kind
  splitEnabled.value = false
  const p = tpl.payload
  if (p.currency) currency.value = p.currency
  if (p.account) funding.value = p.account
  if (tpl.tx_kind === 'transfer') {
    if (p.to_account) toAccount.value = p.to_account
  } else if (p.category) {
    category.value = p.category
  }
  payee.value = p.payee ?? ''
  narration.value = p.narration ?? ''
  amountExpr.value = p.amount ?? ''
  if (p.payee) showMore.value = true
  reconcileSelectedAccounts()
  syncCurrenciesFromAccounts()
  if (!p.amount) {
    nextTick(() => amountInputRef.value?.focus())
  }
}

watch(() => props.open, async isOpen => {
  if (!isOpen) return
  resetForm()
  if (props.preset) {
    applyTemplate(props.preset)
  }
  await Promise.all([loadSuggestions(), loadAccountsForDay(day.value)])
  if (props.preset) {
    applyTemplate(props.preset)
  } else {
    currency.value = accountList.value?.currency ?? sug.value?.operating_currency ?? 'CNY'
    targetCurrency.value = currency.value
    reconcileSelectedAccounts()
    syncCurrenciesFromAccounts()
  }
})

watch(phase, state => {
  if (state !== 'completed') return
  const id = resultId.value
  reset()
  emit('saved', id)
  emit('update:open', false)
})

function toggleSplit() {
  splitEnabled.value = !splitEnabled.value
  if (splitEnabled.value) {
    const firstAcc = category.value || activeCategories.value[0]?.name || ''
    const secondAcc = activeCategories.value.find(a => a.name !== firstAcc)?.name || firstAcc
    splitLegs.value = [
      { account: firstAcc, amount: evaluatedAmount.value || '' },
      { account: secondAcc, amount: '' },
    ]
  }
}

function addSplitLeg() {
  splitLegs.value.push({ account: activeCategories.value[0]?.name || '', amount: '' })
}
function removeSplitLeg(idx: number) {
  if (splitLegs.value.length > 2) splitLegs.value.splice(idx, 1)
}

function pickPayee(item: { payee: string; last_category: string | null; last_account: string | null; last_narration: string }) {
  payee.value = item.payee
  showPayeeMenu.value = false
  const activeSet = new Set(accounts.value.filter(a => a.active).map(a => a.name))
  if (item.last_category && activeSet.has(item.last_category) && mode.value !== 'transfer') {
    if ((mode.value === 'expense' && item.last_category.startsWith('Expenses:'))
      || (mode.value === 'income' && item.last_category.startsWith('Income:'))) {
      category.value = item.last_category
    }
  }
  if (item.last_account && activeSet.has(item.last_account)) {
    funding.value = item.last_account
  }
  if (!narration.value && item.last_narration) {
    narration.value = item.last_narration
  }
}

const canSubmit = computed(() => {
  if (locked.value || loadError.value || !day.value || !funding.value) return false
  if (mode.value === 'transfer') {
    return !!buildTransferPostings({
      fromAccount: funding.value,
      toAccount: toAccount.value,
      sourceAmount: evaluatedAmount.value,
      sourceCurrency: currency.value,
      sourcePrecision: precisionOf(currency.value),
      targetAmount: targetAmount.value,
      targetCurrency: targetCurrency.value,
      targetPrecision: precisionOf(targetCurrency.value),
      feeAmount: feeAmount.value,
      feeAccount: feeAccount.value,
    })
  }
  if (splitEnabled.value) {
    return !!buildSplitPostings(mode.value, funding.value, splitLegs.value, currency.value, precisionOf(currency.value))
  }
  return !!category.value && isPositive(evaluatedAmount.value)
})

function toggleTagOrLink(kind: 'tag' | 'link', slugVal: string) {
  const list = kind === 'tag' ? selectedTags.value : selectedLinks.value
  const idx = list.indexOf(slugVal)
  if (idx >= 0) list.splice(idx, 1)
  else list.push(slugVal)
}

function save() {
  if (!canSubmit.value) return
  const basePayload: Record<string, unknown> = {
    day: day.value,
    narration: narration.value.trim(),
    flag: flag.value,
    ...(selectedTags.value.length ? { tags: selectedTags.value } : {}),
    ...(selectedLinks.value.length ? { links: selectedLinks.value } : {}),
    ...(payee.value.trim() ? { payee: payee.value.trim() } : {}),
    ...(activeTemplateId.value ? { template_id: activeTemplateId.value } : {}),
  }

  if (mode.value === 'transfer') {
    const built = buildTransferPostings({
      fromAccount: funding.value,
      toAccount: toAccount.value,
      sourceAmount: evaluatedAmount.value,
      sourceCurrency: currency.value,
      sourcePrecision: precisionOf(currency.value),
      targetAmount: targetAmount.value,
      targetCurrency: targetCurrency.value,
      targetPrecision: precisionOf(targetCurrency.value),
      feeAmount: feeAmount.value,
      feeAccount: feeAccount.value,
    })
    if (!built) return
    submit('/api/v1/transactions', { ...basePayload, tx_kind: 'transfer', postings: built.postings })
    return
  }

  if (splitEnabled.value) {
    const postings = buildSplitPostings(
      mode.value,
      funding.value,
      splitLegs.value,
      currency.value,
      precisionOf(currency.value),
    )
    if (!postings) return
    submit('/api/v1/transactions', { ...basePayload, tx_kind: 'split', postings })
    return
  }

  const debit = mode.value === 'expense' ? category.value : funding.value
  const credit = mode.value === 'expense' ? funding.value : category.value
  submit('/api/v1/transactions', {
    ...basePayload,
    tx_kind: mode.value,
    debit,
    credit,
    amount: evaluatedAmount.value,
    currency: currency.value,
  })
}

async function saveAsTemplate() {
  if (savingTemplate.value || !tplName.value.trim()) return
  savingTemplate.value = true
  tplNotice.value = ''
  try {
    const payload: Record<string, unknown> = {
      account: funding.value || undefined,
      currency: currency.value || undefined,
      payee: payee.value.trim() || undefined,
      narration: narration.value.trim() || undefined,
    }
    if (mode.value === 'transfer') payload.to_account = toAccount.value || undefined
    else payload.category = category.value || undefined
    if (tplKeepAmount.value && isPositive(evaluatedAmount.value)) {
      payload.amount = evaluatedAmount.value
    }
    const res = await fetch('/api/v1/templates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: tplName.value.trim(),
        tx_kind: mode.value,
        is_pinned: tplPinned.value,
        payload,
      }),
    })
    if (!res.ok) throw new Error()
    tplNotice.value = '已保存快捷模板'
    showSaveTemplate.value = false
    tplName.value = ''
    emit('templateSaved')
  } catch {
    tplNotice.value = '模板保存失败，请检查名称或金额'
  } finally {
    savingTemplate.value = false
  }
}

function close() {
  if (locked.value) return
  emit('update:open', false)
}

function onKeydown(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
    event.preventDefault()
    save()
  }
}
</script>

<template>
  <DialogRoot :open="open" @update:open="val => { if (!val) close() }">
    <DialogOverlay class="v5-shade" />
    <DialogContent class="v5-composer" @keydown="onKeydown">
      <header class="composer-head">
        <DialogTitle>记一笔</DialogTitle>
        <div class="head-actions">
          <button type="button" class="desktop-keypad-btn" :aria-pressed="showKeypadDesktop" aria-label="切换计算键盘" @click="showKeypadDesktop = !showKeypadDesktop">
            <Calculator :size="18" />
          </button>
          <button type="button" aria-label="关闭记账" :disabled="locked" @click="close"><X :size="20" /></button>
        </div>
      </header>
      <DialogDescription class="sr-only">录入支出、收入、转账、跨币种换汇或多腿拆分交易</DialogDescription>

      <div class="mode-tabs" role="tablist" aria-label="交易类型">
        <button type="button" role="tab" :aria-selected="mode === 'expense'" :class="{ active: mode === 'expense' }" :disabled="locked" @click="mode = 'expense'">支出</button>
        <button type="button" role="tab" :aria-selected="mode === 'income'" :class="{ active: mode === 'income' }" :disabled="locked" @click="mode = 'income'">收入</button>
        <button type="button" role="tab" :aria-selected="mode === 'transfer'" :class="{ active: mode === 'transfer' }" :disabled="locked" @click="mode = 'transfer'">转账</button>
      </div>

      <section v-if="templates.length" class="tpl-strip" aria-label="快捷模板">
        <button v-for="tpl in templates" :key="tpl.id" type="button" class="chip" :class="{ picked: activeTemplateId === tpl.id }" :disabled="locked" @click="applyTemplate(tpl)">
          <Zap :size="13" />
          <span>{{ tpl.icon ? tpl.icon + ' ' : '' }}{{ tpl.name }}</span>
          <small v-if="tpl.payload.amount"><MoneyText :value="tpl.payload.amount" :currency="tpl.payload.currency || currency" /></small>
        </button>
      </section>

      <aside v-if="loadError" class="alert-box" role="alert">
        无法读取账户与推荐数据，请检查账本投影。
        <button type="button" @click="loadSuggestions(); loadAccountsForDay(day)">重试</button>
      </aside>

      <form class="composer-form" @submit.prevent="save">
        <fieldset :disabled="locked">
          <div v-if="!splitEnabled" class="amount-box">
            <label class="amount-label">
              <span>{{ isCrossCurrency ? '转出本金' : '金额' }} ({{ currency }})</span>
              <input
                ref="amountInputRef"
                v-model="amountExpr"
                type="text"
                inputmode="decimal"
                placeholder="0.00（支持 12.5+8）"
                autocomplete="off"
                aria-label="金额"
              />
            </label>
            <p v-if="hasExpressionOp && evaluatedAmount" class="expr-preview" aria-live="polite">= {{ evaluatedAmount }} {{ currency }}</p>
          </div>

          <p v-if="inactiveHint" class="warn-hint" role="status">{{ inactiveHint }}</p>

          <!-- Expense / Income categories -->
          <template v-if="mode !== 'transfer'">
            <template v-if="!splitEnabled">
              <div v-if="recCategories.length" class="pills" aria-label="常用分类">
                <button
                  v-for="cat in recCategories"
                  :key="cat.name"
                  type="button"
                  class="pill"
                  :class="{ picked: category === cat.name }"
                  @click="category = cat.name"
                >{{ cat.alias }}</button>
              </div>
              <label class="field">
                <span>{{ mode === 'income' ? '收入分类' : '支出分类' }}</span>
                <select v-model="category" aria-label="分类" required>
                  <option value="" disabled>选择分类</option>
                  <option v-for="acc in activeCategories" :key="acc.name" :value="acc.name">{{ acc.alias }} ({{ acc.name }})</option>
                </select>
              </label>
            </template>

            <!-- Inline multi-leg split editor -->
            <section v-else class="split-box" aria-label="拆分多笔分录">
              <div class="split-head">
                <strong>拆分明细 ({{ currency }})</strong>
                <span>合计 {{ totalSplitAmount }}</span>
              </div>
              <div v-for="(leg, index) in splitLegs" :key="index" class="split-row">
                <select v-model="leg.account" :aria-label="`拆分分类 ${index + 1}`" required>
                  <option value="" disabled>选择分类</option>
                  <option v-for="acc in activeCategories" :key="acc.name" :value="acc.name">{{ acc.alias }}</option>
                </select>
                <input
                  v-model="leg.amount"
                  type="text"
                  inputmode="decimal"
                  placeholder="金额"
                  :aria-label="`拆分金额 ${index + 1}`"
                  required
                />
                <button v-if="splitLegs.length > 2" type="button" class="icon-btn" :aria-label="`删除第 ${index + 1} 行`" @click="removeSplitLeg(index)">
                  <Trash2 :size="15" />
                </button>
              </div>
              <button type="button" class="link-btn" @click="addSplitLeg"><Plus :size="15" />添加一行拆分</button>
            </section>

            <!-- Funding account -->
            <div v-if="recFunding.length" class="pills" aria-label="常用账户">
              <button
                v-for="acc in recFunding"
                :key="acc.name"
                type="button"
                class="pill"
                :class="{ picked: funding === acc.name }"
                @click="funding = acc.name"
              >{{ acc.alias }}</button>
            </div>
            <div class="row-2">
              <label class="field">
                <span>{{ mode === 'income' ? '收款账户' : '付款账户' }}</span>
                <select v-model="funding" aria-label="资金账户" required>
                  <option value="" disabled>选择账户</option>
                  <option v-for="acc in activeFunding" :key="acc.name" :value="acc.name">{{ acc.alias }}</option>
                </select>
              </label>
              <label class="field">
                <span>记账日期</span>
                <input v-model="day" type="date" aria-label="记账日期" required />
              </label>
            </div>
          </template>

          <!-- Transfer accounts + Cross-currency @@ & Fee -->
          <template v-else>
            <div class="row-2">
              <label class="field">
                <span>转出账户</span>
                <select v-model="funding" aria-label="转出账户" required>
                  <option value="" disabled>选择转出</option>
                  <option v-for="acc in activeFunding" :key="acc.name" :value="acc.name">{{ acc.alias }}</option>
                </select>
              </label>
              <label class="field">
                <span>转入账户</span>
                <select v-model="toAccount" aria-label="转入账户" required>
                  <option value="" disabled>选择转入</option>
                  <option v-for="acc in activeFunding.filter(a => a.name !== funding)" :key="acc.name" :value="acc.name">{{ acc.alias }}</option>
                </select>
              </label>
            </div>
            <div class="row-2">
              <label class="field">
                <span>转出币种</span>
                <select v-model="currency" aria-label="转出币种" :disabled="selectedFromObj?.currencies.length === 1">
                  <option v-for="c in commodities" :key="c.code" :value="c.code">{{ c.code }}</option>
                </select>
              </label>
              <label class="field">
                <span>转入币种</span>
                <select v-model="targetCurrency" aria-label="转入币种" :disabled="selectedToObj?.currencies.length === 1">
                  <option v-for="c in commodities" :key="c.code" :value="c.code">{{ c.code }}</option>
                </select>
              </label>
            </div>

            <section v-if="isCrossCurrency" class="fx-box" aria-label="跨币种换汇与手续费">
              <label class="field">
                <span>转入金额 ({{ targetCurrency }})</span>
                <input v-model="targetAmount" type="text" inputmode="decimal" placeholder="实际到账金额" aria-label="转入金额" required />
              </label>
              <p v-if="rateText" class="fx-meta">隐含汇率：1 {{ targetCurrency }} ≈ {{ rateText }} {{ currency }}</p>
              <div class="row-2">
                <label class="field">
                  <span>手续费另扣 ({{ currency }}，选填)</span>
                  <input v-model="feeAmount" type="text" inputmode="decimal" placeholder="0.00" aria-label="手续费金额" />
                </label>
                <label class="field">
                  <span>手续费科目</span>
                  <select v-model="feeAccount" aria-label="手续费科目" :required="isPositive(feeAmount)">
                    <option value="">选择手续费科目</option>
                    <option v-for="acc in feeAccounts" :key="acc.name" :value="acc.name">{{ acc.alias }}</option>
                  </select>
                </label>
              </div>
              <p v-if="totalDebitText" class="fx-meta">合计扣款：<strong>{{ totalDebitText }} {{ currency }}</strong></p>
            </section>

            <label class="field">
              <span>记账日期</span>
              <input v-model="day" type="date" aria-label="记账日期" required />
            </label>
          </template>

          <label class="field">
            <span>备注</span>
            <input v-model="narration" type="text" maxlength="500" placeholder="添加备注…" aria-label="备注" />
          </label>

          <!-- More options toggle -->
          <button type="button" class="more-toggle" :aria-expanded="showMore" @click="showMore = !showMore">
            <component :is="showMore ? ChevronDown : ChevronRight" :size="16" />
            更多选项（币种 / 商户联想 / 核对标记 / 拆分 / 存模板）
          </button>

          <div v-if="showMore" class="more-panel">
            <div class="row-2">
              <label v-if="mode !== 'transfer'" class="field">
                <span>币种</span>
                <select v-model="currency" aria-label="币种">
                  <option v-for="c in commodities" :key="c.code" :value="c.code">{{ c.code }}</option>
                </select>
              </label>
              <label class="field">
                <span>核对状态</span>
                <select v-model="flag" aria-label="核对状态">
                  <option value="*">已核对 (*)</option>
                  <option value="!">待核对 (!)</option>
                </select>
              </label>
            </div>

            <div class="payee-wrap">
              <label class="field">
                <span>交易方 / 商户</span>
                <input
                  v-model="payee"
                  type="text"
                  maxlength="200"
                  placeholder="输入或选择历史商户"
                  aria-label="交易方"
                  autocomplete="off"
                  @focus="showPayeeMenu = true"
                />
              </label>
              <ul v-if="showPayeeMenu && filteredPayees.length" class="payee-list" role="listbox" aria-label="历史商户联想">
                <li v-for="item in filteredPayees" :key="item.payee">
                  <button type="button" @click="pickPayee(item)">
                    <strong>{{ item.payee }}</strong>
                    <small>{{ item.count }} 次</small>
                  </button>
                </li>
              </ul>
            </div>

            <div v-if="availableLabels.length" class="pills" aria-label="选择标签与项目">
              <button
                v-for="lbl in availableLabels"
                :key="lbl.kind + lbl.slug"
                type="button"
                class="pill"
                :class="{ picked: (lbl.kind === 'tag' ? selectedTags : selectedLinks).includes(lbl.slug) }"
                @click="toggleTagOrLink(lbl.kind, lbl.slug)"
              >{{ lbl.kind === 'tag' ? '#' : '^' }}{{ lbl.display_name }}</button>
            </div>

            <div class="more-actions">
              <button v-if="mode !== 'transfer'" type="button" class="secondary-btn" :aria-pressed="splitEnabled" @click="toggleSplit">
                {{ splitEnabled ? '退出多腿拆分' : '拆分多笔分录' }}
              </button>
              <button type="button" class="secondary-btn" @click="showSaveTemplate = !showSaveTemplate">
                <BookmarkPlus :size="15" />存为快捷模板
              </button>
            </div>

            <div v-if="showSaveTemplate" class="tpl-save-box">
              <label class="field">
                <span>模板名称</span>
                <input v-model="tplName" type="text" maxlength="40" placeholder="如：早安咖啡" aria-label="模板名称" />
              </label>
              <div class="tpl-checks">
                <label><input v-model="tplKeepAmount" type="checkbox" />保留当前金额</label>
                <label><input v-model="tplPinned" type="checkbox" />固定到首页</label>
              </div>
              <button type="button" class="primary" :disabled="savingTemplate || !tplName.trim()" @click="saveAsTemplate">
                {{ savingTemplate ? '保存中…' : '保存模板' }}
              </button>
            </div>
            <p v-if="tplNotice" class="eyebrow" role="status">{{ tplNotice }}</p>
          </div>
        </fieldset>

        <aside v-if="phase === 'failed'" class="alert-box" role="alert">
          未保存交易（{{ errorCode || '校验未通过' }}）。请检查金额精度、账户启用日期及币种限制。
        </aside>
        <aside v-if="phase === 'unconfirmed'" class="alert-box" role="alert">
          <span>提交结果未确认，请勿重复提交。</span>
          <button type="button" :disabled="checking" @click="check">核对提交结果</button>
        </aside>

        <div class="keypad-wrap" :class="{ 'desktop-visible': showKeypadDesktop }">
          <AmountKeypad
            v-if="!splitEnabled"
            v-model="amountExpr"
            :disabled="locked"
            :can-submit="canSubmit"
            :submit-label="phase === 'saving' ? '保存中…' : '保存记账'"
            @submit="save"
          />
        </div>

        <footer class="composer-foot" :class="{ 'mobile-hide': !splitEnabled }">
          <button type="button" :disabled="locked" @click="close">取消</button>
          <button type="submit" class="primary" :disabled="!canSubmit">
            {{ phase === 'saving' ? '保存中…' : '保存记账' }}
          </button>
        </footer>
      </form>
    </DialogContent>
  </DialogRoot>
</template>

<style scoped>
.sr-only { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }
.v5-shade, .v5-composer { position:fixed; inset:0; z-index:30; }
.v5-shade { background: rgba(17, 24, 39, 0.42); }
.v5-composer {
  left: auto; width: 468px; max-width: 100vw; background: var(--surface); color: var(--ink);
  overflow-y: auto; overscroll-behavior: contain; padding: 16px 20px 22px;
  border-left: 1px solid var(--line); box-shadow: var(--shadow-lg);
  display: flex; flex-direction: column; gap: 12px;
}
.composer-head {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding-bottom: 10px; border-bottom: 1px solid var(--line); flex-shrink: 0;
}
.head-actions, .split-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.composer-foot {
  display: flex; align-items: center; justify-content: flex-end; gap: 8px;
  padding-top: 12px; border-top: 1px solid var(--line); margin-top: 4px; flex-shrink: 0;
}
.composer-head h2 { margin: 0; font-size: 16px; font-weight: 700; }
.mode-tabs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 3px; background: var(--subtle); padding: 3px; border-radius: var(--radius-md); flex-shrink: 0; }
.mode-tabs button { min-height: 32px; border-radius: 6px; color: var(--muted); font-size: 13px; }
.mode-tabs button.active { background: var(--surface); color: var(--ink); font-weight: 600; box-shadow: var(--shadow-sm); }
.tpl-strip { display: flex; gap: 6px; overflow-x: auto; padding-bottom: 2px; max-width: 100%; flex-shrink: 0; }
.chip { flex: none; min-height: 30px; padding: 3px 10px; font-size: 12px; border: 1px solid transparent; background: var(--soft); color: var(--brand-text); border-radius: var(--radius-sm); gap: 4px; font-weight: 600; }
.chip.picked { border-color: var(--accent); }
.chip small :deep(.money) { display: inline; font-size: 11.5px; margin: 0; font-weight: 600; color: inherit; }
.composer-form, fieldset { display: grid; gap: 11px; min-width: 0; }
.amount-box { background: var(--subtle); border: 1.5px solid var(--line); border-radius: var(--radius-lg); padding: 10px 14px; transition: border-color .15s, background .15s; }
.amount-box:focus-within { border-color: var(--accent); background: var(--surface); }
.amount-label { display: grid; gap: 3px; font-size: 12px; font-weight: 600; color: var(--muted); }
.amount-label input { font-size: 26px; font-weight: 700; color: var(--ink); background: transparent; border: none; outline: none; padding: 2px 0; width: 100%; }
.expr-preview { font-size: 12.5px; color: var(--brand-text); font-weight: 600; margin-top: 3px; }
.pills { display: flex; flex-wrap: wrap; gap: 6px; }
.pill { min-height: 30px; padding: 4px 10px; font-size: 12.5px; border: 1px solid var(--line); background: var(--surface); color: var(--ink); border-radius: var(--radius-md); font-weight: 500; }
.pill.picked { border-color: var(--accent); background: var(--soft); color: var(--brand-text); font-weight: 600; }
.field { display: grid; gap: 5px; min-width: 0; font-size: 12px; font-weight: 600; color: var(--muted); }
.field input, .field select { min-height: 38px; border: 1px solid var(--line); background: var(--surface); color: var(--ink); padding: 6px 10px; border-radius: var(--radius-md); font-size: 13.5px; font-weight: 400; width: 100%; }
.row-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.fx-box, .split-box, .more-panel, .tpl-save-box { display:grid; gap:10px; padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:12px; }
.fx-meta { font-size:13px; color:var(--muted); }
.split-row { display:grid; grid-template-columns:minmax(0,1.4fr) minmax(0,1fr) auto; gap:8px; align-items:center; }
.split-row select, .split-row input { min-height:38px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 8px; border-radius:8px; font-size:14px; min-width:0; }
.icon-btn { min-height:36px; width:36px; padding:0; color:var(--muted); }
.link-btn, .more-toggle { justify-content:flex-start; min-height:36px; padding:4px 6px; font-size:13px; color:var(--accent); }
.payee-wrap { position:relative; }
.payee-list { margin-top:4px; border:1px solid var(--line); background:var(--surface); border-radius:10px; overflow:hidden; }
.payee-list button { width:100%; justify-content:space-between; min-height:36px; padding:6px 10px; border-radius:0; color:var(--ink); font-weight:500; font-size:13px; }
.more-actions { display:flex; flex-wrap:wrap; gap:8px; }
.secondary-btn { border:1px solid var(--line); background:var(--surface); color:var(--ink); font-size:13px; min-height:36px; padding:4px 10px; }
.tpl-checks { display:flex; gap:14px; font-size:13px; color:var(--ink); }
.tpl-checks label { display:flex; align-items:center; gap:6px; }
.warn-hint { font-size:13px; color:#b45309; background:#fef3c7; padding:8px 10px; border-radius:8px; }
.alert-box { padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:12px; font-size:13px; color:var(--muted); display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.keypad-wrap { display:none; }
.keypad-wrap.desktop-visible { display:block; }
.composer-foot { margin-top:4px; }
@media(max-width:1279px) { .v5-composer { width:420px; } }
@media(max-width:767px) {
  .desktop-keypad-btn { display:none; }
  .v5-composer {
    top:auto; width:100%; max-height:92dvh; border-left:none; border-radius:20px 20px 0 0;
    padding:14px 16px max(16px,env(safe-area-inset-bottom));
  }
  .field input, .field select, .split-row input, .split-row select { font-size:16px; }
  .keypad-wrap { display:block; }
  .composer-foot.mobile-hide { display:none; }
}
</style>
