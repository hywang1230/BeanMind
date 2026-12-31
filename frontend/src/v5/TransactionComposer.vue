<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { BookmarkPlus, Calculator, Calendar, ChevronDown, ChevronRight, Plus, Trash2, X, Zap } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { evaluateAmountExpression } from '../utils/amountExpression'
import { addAmounts, isPositive, isZero, quantizeAmount } from '../utils/decimal'
import { accountOptionLabel, accountSelectOptions, type Account, type AccountList } from './accounts'
import AmountKeypad from './AmountKeypad.vue'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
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
  templateUsed: []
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
const flag = ref<string>('*')
const selectedTags = ref<string[]>([])
const selectedLinks = ref<string[]>([])
const availableLabels = ref<Array<{ kind: 'tag' | 'link'; slug: string; display_name: string }>>([])
const activeTemplateId = ref<string | null>(null)

const showMore = ref(false)
const showKeypadDesktop = ref(false)
const showKeypadMobile = ref(true)
const showPayeeMenu = ref(false)
const isMobile = ref(typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia('(max-width: 767px)').matches : false)
let mql: MediaQueryList | null = null
const onMediaChange = (e: MediaQueryListEvent) => { isMobile.value = e.matches }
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
const scrollRef = ref<HTMLElement | null>(null)
const justSaved = ref(false)
watch(amountExpr, value => { if (value) justSaved.value = false })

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

const categoryOptions = computed(() => accountSelectOptions(activeCategories.value))
const fundingOptions = computed(() => accountSelectOptions(activeFunding.value))
const toAccountOptions = computed(() => accountSelectOptions(activeFunding.value.filter(a => a.name !== funding.value)))
const feeAccountOptions = computed(() => accountSelectOptions(feeAccounts.value))
const currencyOptions = computed<SelectOption[]>(() =>
  commodities.value.map(c => ({ value: c.code, label: c.code, keywords: `${c.code} 币种` })),
)
const flagOptions: SelectOption[] = [
  { value: '*', label: '已核对 (*)' },
  { value: '!', label: '待核对 (!)' },
]

const hasExpressionOp = computed(() => /[+-]/.test(amountExpr.value.slice(1)))
const evaluatedAmount = computed(() => {
  if (!amountExpr.value.trim()) return ''
  return evaluateAmountExpression(amountExpr.value, {
    allowNegative: mode.value !== 'transfer',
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
    const res = await fetch(`/api/v1/accounts?day=${encodeURIComponent(targetDay)}&include_balances=false`, { cache: 'no-store' })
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
  showPayeeMenu.value = false
  justSaved.value = false
  showKeypadMobile.value = true
  splitEnabled.value = false
  splitLegs.value = [{ account: '', amount: '' }, { account: '', amount: '' }]
  showSaveTemplate.value = false
  tplName.value = ''
  tplKeepAmount.value = true
  tplPinned.value = true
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
  const usedTpl = !!activeTemplateId.value
  const previousDay = day.value
  resetForm()
  // Changing back to today triggers the day watcher to load that day's accounts.
  if (day.value === previousDay) reconcileSelectedAccounts()
  justSaved.value = true
  emit('saved', id)
  if (usedTpl) emit('templateUsed')
  nextTick(() => {
    if (scrollRef.value) scrollRef.value.scrollTop = 0
    amountInputRef.value?.focus({ preventScroll: true })
  })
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
  return !!category.value && !!evaluatedAmount.value && !isZero(evaluatedAmount.value)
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

function openMobileKeypad() {
  if (!isMobile.value || splitEnabled.value || locked.value) return
  showKeypadMobile.value = true
}

function onFormAreaInteract(event: Event) {
  if (!isMobile.value || !showKeypadMobile.value) return
  const target = event.target as HTMLElement | null
  if (target?.closest('.amount-box')) return
  // Keep the button under the finger until the browser dispatches its click.
  if (event.type !== 'click' && target?.closest('button')) return
  showKeypadMobile.value = false
}

onMounted(() => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    mql = window.matchMedia('(max-width: 767px)')
    isMobile.value = mql.matches
    mql.addEventListener('change', onMediaChange)
  }
})

onBeforeUnmount(() => {
  mql?.removeEventListener('change', onMediaChange)
})
</script>

<template>
  <DialogRoot :open="open" @update:open="val => { if (!val) close() }">
    <DialogOverlay class="v5-shade" />
    <DialogContent class="v5-composer" @keydown="onKeydown">
      <header class="composer-head">
        <DialogTitle class="composer-title">记一笔</DialogTitle>
        <div class="mode-tabs" role="tablist" aria-label="交易类型">
          <button type="button" role="tab" :aria-selected="mode === 'expense'" :class="{ active: mode === 'expense' }" :disabled="locked" @click="mode = 'expense'">支出</button>
          <button type="button" role="tab" :aria-selected="mode === 'income'" :class="{ active: mode === 'income' }" :disabled="locked" @click="mode = 'income'">收入</button>
          <button type="button" role="tab" :aria-selected="mode === 'transfer'" :class="{ active: mode === 'transfer' }" :disabled="locked" @click="mode = 'transfer'">转账</button>
        </div>
        <div class="head-actions">
          <button type="button" class="desktop-keypad-btn" :aria-pressed="showKeypadDesktop" aria-label="切换计算键盘" @click="showKeypadDesktop = !showKeypadDesktop">
            <Calculator :size="18" />
          </button>
          <button type="button" class="close-btn" aria-label="关闭记账" :disabled="locked" @click="close"><X :size="20" /></button>
        </div>
      </header>
      <DialogDescription class="sr-only">录入支出、收入、转账、跨币种换汇或多腿拆分交易</DialogDescription>

      <form class="composer-form" :class="{ 'composer-form-transfer': mode === 'transfer' }" @submit.prevent="save">
        <div ref="scrollRef" class="composer-scroll" @pointerdown.capture="onFormAreaInteract" @focusin="onFormAreaInteract" @click.capture="onFormAreaInteract">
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

          <fieldset :disabled="locked">
          <div v-if="mode === 'transfer' || !splitEnabled" class="composer-primary" :class="{ 'transfer-primary': mode === 'transfer' }">
            <div v-if="!splitEnabled" class="amount-box" :class="{ 'keypad-active': isMobile && showKeypadMobile }" @click="openMobileKeypad">
              <label class="amount-label">
                <span class="amount-caption-row">
                  <span>{{ isCrossCurrency ? '转出本金' : '金额' }} ({{ currency }})</span>
                  <small class="amount-hint" role="status">{{ justSaved ? '已保存，可继续记账' : '支持 12.5+8' }}</small>
                </span>
                <input
                  ref="amountInputRef"
                  v-model="amountExpr"
                  type="text"
                  :inputmode="isMobile ? 'none' : 'decimal'"
                  :readonly="isMobile"
                  placeholder="0.00"
                  autocomplete="off"
                  aria-label="金额"
                  @focus="openMobileKeypad"
                />
              </label>
              <p v-if="hasExpressionOp && evaluatedAmount" class="expr-preview" aria-live="polite">= {{ evaluatedAmount }} {{ currency }}</p>
            </div>
            <label v-if="mode === 'transfer'" class="transfer-date-card">
              <span>记账日期</span>
              <span class="transfer-date-wrap">
                <span class="date-display" aria-hidden="true">{{ day || '选择日期' }}</span>
                <Calendar :size="15" class="date-icon" aria-hidden="true" />
                <input v-model="day" type="date" aria-label="记账日期" class="native-date-input" required />
              </span>
            </label>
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
                  :title="accountOptionLabel(cat)"
                  @click="category = cat.name"
                >{{ cat.alias }}</button>
              </div>
              <div class="field">
                <span>{{ mode === 'income' ? '收入分类' : '支出分类' }}</span>
                <AppleSelect v-model="category" aria-label="分类" placeholder="选择分类" :options="categoryOptions" :disabled="locked" />
              </div>
            </template>

            <!-- Inline multi-leg split editor -->
            <section v-else class="split-box" aria-label="拆分多笔分录">
              <div class="split-head">
                <strong>拆分明细 ({{ currency }})</strong>
                <span>合计 {{ totalSplitAmount }}</span>
              </div>
              <div v-for="(leg, index) in splitLegs" :key="index" class="split-row">
                <AppleSelect
                  v-model="leg.account"
                  :aria-label="`拆分分类 ${index + 1}`"
                  placeholder="选择分类"
                  :options="categoryOptions"
                  :disabled="locked"
                />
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
                :title="accountOptionLabel(acc)"
                @click="funding = acc.name"
              >{{ acc.alias }}</button>
            </div>
            <div class="composer-grid-2 composer-funding-row">
              <div class="field">
                <span>{{ mode === 'income' ? '收款账户' : '付款账户' }}</span>
                <AppleSelect v-model="funding" aria-label="资金账户" :placeholder="mode === 'income' ? '选择收款账户' : '选择付款账户'" :options="fundingOptions" :disabled="locked" />
              </div>
              <label class="field">
                <span>记账日期</span>
                <span class="date-field">
                  <span class="date-display" aria-hidden="true">{{ day || '选择日期' }}</span>
                  <Calendar :size="15" class="date-icon" aria-hidden="true" />
                  <input v-model="day" type="date" aria-label="记账日期" class="native-date-input" required />
                </span>
              </label>
            </div>
          </template>

          <!-- Transfer accounts + Cross-currency @@ & Fee -->
          <template v-else>
            <div class="transfer-layout">
              <div class="transfer-accounts">
                <section class="transfer-account-card" aria-label="转出账户与币种">
                  <header class="transfer-card-head">
                    <span class="transfer-badge">转出</span>
                    <span class="transfer-card-note">扣款账户与币种</span>
                  </header>
                  <div class="transfer-field">
                    <span>转出账户</span>
                    <AppleSelect v-model="funding" aria-label="转出账户" placeholder="选择转出账户" :options="fundingOptions" :disabled="locked" />
                  </div>
                  <div class="transfer-currency-row">
                    <span class="transfer-currency-label">转出币种</span>
                    <div class="transfer-currency-control">
                      <AppleSelect
                        v-model="currency"
                        aria-label="转出币种"
                        placeholder="选择币种"
                        :options="currencyOptions"
                        :searchable="false"
                        :disabled="locked || selectedFromObj?.currencies.length === 1"
                      />
                    </div>
                  </div>
                </section>

                <section class="transfer-account-card" aria-label="转入账户与币种">
                  <header class="transfer-card-head">
                    <span class="transfer-badge">转入</span>
                    <span class="transfer-card-note">入账账户与币种</span>
                  </header>
                  <div class="transfer-field">
                    <span>转入账户</span>
                    <AppleSelect v-model="toAccount" aria-label="转入账户" placeholder="选择转入账户" :options="toAccountOptions" :disabled="locked" />
                  </div>
                  <div class="transfer-currency-row">
                    <span class="transfer-currency-label">转入币种</span>
                    <div class="transfer-currency-control">
                      <AppleSelect
                        v-model="targetCurrency"
                        aria-label="转入币种"
                        placeholder="选择币种"
                        :options="currencyOptions"
                        :searchable="false"
                        :disabled="locked || selectedToObj?.currencies.length === 1"
                      />
                    </div>
                  </div>
                </section>
              </div>

              <section v-if="isCrossCurrency" class="fx-box transfer-fx" aria-label="跨币种换汇与手续费">
                <label class="field">
                  <span>转入金额 ({{ targetCurrency }})</span>
                  <input v-model="targetAmount" type="text" inputmode="decimal" placeholder="实际到账金额" aria-label="转入金额" required />
                </label>
                <p v-if="rateText" class="fx-meta">隐含汇率：1 {{ targetCurrency }} ≈ {{ rateText }} {{ currency }}</p>
                <div class="composer-grid-2 composer-funding-row">
                  <label class="field">
                    <span>手续费另扣 ({{ currency }}，选填)</span>
                    <input v-model="feeAmount" type="text" inputmode="decimal" placeholder="0.00" aria-label="手续费金额" />
                  </label>
                  <div class="field">
                    <span>手续费科目</span>
                    <AppleSelect
                      v-model="feeAccount"
                      aria-label="手续费科目"
                      placeholder="选择手续费科目"
                      empty-label="不指定手续费科目"
                      :options="feeAccountOptions"
                      :disabled="locked"
                    />
                  </div>
                </div>
                <p v-if="totalDebitText" class="fx-meta">合计扣款：<strong>{{ totalDebitText }} {{ currency }}</strong></p>
              </section>
            </div>
          </template>

          <label class="field">
            <span>备注</span>
            <input v-model="narration" type="text" maxlength="500" placeholder="添加备注…" aria-label="备注" />
          </label>

          <!-- More options toggle -->
          <button type="button" class="more-toggle" :class="{ open: showMore }" :aria-expanded="showMore" @click="showMore = !showMore">
            <span class="more-toggle-main">
              <component :is="showMore ? ChevronDown : ChevronRight" :size="17" class="more-toggle-chevron" />
              <span class="more-toggle-copy">
                <strong>更多选项</strong>
                <small>{{ mode === 'transfer' ? '商户联想 · 核对标记 · 存模板' : '币种 · 商户联想 · 核对标记 · 拆分 · 存模板' }}</small>
              </span>
            </span>
          </button>

          <div v-if="showMore" class="more-panel">
            <div class="composer-grid-2" :class="{ single: mode === 'transfer' }">
              <div v-if="mode !== 'transfer'" class="field">
                <span>币种</span>
                <AppleSelect
                  v-model="currency"
                  aria-label="币种"
                  placeholder="选择币种"
                  :options="currencyOptions"
                  :searchable="false"
                  :disabled="locked"
                />
              </div>
              <div class="field">
                <span>核对状态</span>
                <AppleSelect
                  v-model="flag"
                  aria-label="核对状态"
                  placeholder="选择核对状态"
                  :options="flagOptions"
                  :searchable="false"
                  :disabled="locked"
                />
              </div>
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
        </div>

        <div class="keypad-wrap" :class="{ 'desktop-visible': showKeypadDesktop, 'mobile-sticky': !splitEnabled && showKeypadMobile }">
          <button type="button" class="keypad-collapse-btn" aria-label="收起数字键盘" @click="showKeypadMobile = false">
            <ChevronDown :size="16" />
          </button>
          <AmountKeypad
            v-if="!splitEnabled"
            v-model="amountExpr"
            :disabled="locked"
            :allow-negative="mode !== 'transfer'"
            :can-submit="canSubmit"
            :submit-label="phase === 'saving' ? '保存中…' : '保存记账'"
            @submit="save"
          />
        </div>

        <footer class="composer-foot" :class="{ 'mobile-hide': !splitEnabled && showKeypadMobile }">
          <button type="button" class="cancel-btn" :disabled="locked" @click="close">取消</button>
          <button type="submit" class="primary submit-btn" :disabled="!canSubmit">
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
.v5-shade { background: rgba(29, 29, 31, .42); backdrop-filter: blur(4px); touch-action: none; overscroll-behavior: none; }
.v5-composer {
  left: auto; width: 492px; max-width: 100vw; background: var(--surface); color: var(--ink);
  overflow: hidden; overscroll-behavior: none; touch-action: none; padding: 18px 22px 0;
  border-left: 1px solid var(--line); box-shadow: var(--shadow-lg);
  display: flex; flex-direction: column; gap: 12px;
}
.composer-head {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding-bottom: 10px; border-bottom: 1px solid var(--line); flex-shrink: 0;
  touch-action: none;
}
.composer-title { margin: 0; font-size: 16px; font-weight: 700; flex: none; }
.head-actions, .split-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex: none; }
.close-btn { width: 34px; min-height: 34px; padding: 0; }
.composer-foot {
  display: flex; align-items: center; justify-content: flex-end; gap: 8px;
  padding: 12px 0 20px; border-top: 1px solid var(--line); flex-shrink: 0;
  touch-action: none;
}
.mode-tabs { flex: 1; display: grid; grid-template-columns: repeat(3, 1fr); gap: 3px; background: var(--subtle); padding: 3px; border-radius: var(--radius-md); touch-action: none; }
.mode-tabs button { min-height: 32px; padding: 4px 8px; border-radius: 9px; color: var(--muted); font-size: 13px; touch-action: manipulation; }
.mode-tabs button.active { background: var(--surface); color: var(--ink); font-weight: 600; box-shadow: var(--shadow-sm); }
.tpl-strip { display: flex; gap: 6px; overflow-x: auto; overscroll-behavior-x: contain; touch-action: pan-x; padding-bottom: 2px; max-width: 100%; flex-shrink: 0; }
.chip { flex: none; min-height: 30px; padding: 3px 10px; font-size: 12px; border: 1px solid transparent; background: var(--soft); color: var(--brand-text); border-radius: var(--radius-sm); gap: 4px; font-weight: 600; }
.chip.picked { border-color: var(--accent); }
.chip small :deep(.money) { display: inline; font-size: 11.5px; margin: 0; font-weight: 600; color: inherit; }
.composer-form { flex: 1 1 auto; min-height: 0; min-width: 0; display: flex; flex-direction: column; overflow: hidden; }
.composer-scroll {
  flex: 1 1 auto; min-height: 0; min-width: 0;
  display: flex; flex-direction: column; gap: 11px;
  overflow-y: auto; overflow-x: hidden; overscroll-behavior: none;
  touch-action: pan-y; -webkit-overflow-scrolling: touch;
  margin: 0 -22px; padding: 2px 22px 14px;
}
fieldset { display: grid; gap: 11px; min-width: 0; border: 0; margin: 0; padding: 0; }
.composer-primary { min-width: 0; }
.amount-box { background: var(--subtle); border: 1.5px solid var(--line); border-radius: 20px; padding: 14px 16px; transition: border-color .15s, background .15s; min-width: 0; }
.amount-box:focus-within, .amount-box.keypad-active { border-color: var(--accent); background: var(--surface); }
.amount-label { display: grid; gap: 3px; font-size: 12px; font-weight: 600; color: var(--muted); }
.amount-caption-row { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; min-width: 0; }
.amount-caption-row > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.amount-hint { flex: none; font-size: 11px; font-weight: 500; color: var(--muted-2); white-space: nowrap; }
.amount-label input { font-size: 26px; font-weight: 700; color: var(--ink); background: transparent; border: none; outline: none; padding: 2px 0; width: 100%; min-width: 0; }
.expr-preview { font-size: 12.5px; color: var(--brand-text); font-weight: 600; margin-top: 3px; }
.pills { display: flex; flex-wrap: wrap; gap: 6px; }
.pill { min-height: 30px; padding: 4px 10px; font-size: 12.5px; border: 1px solid var(--line); background: var(--surface); color: var(--ink); border-radius: var(--radius-md); font-weight: 500; }
.pill.picked { border-color: var(--accent); background: var(--soft); color: var(--brand-text); font-weight: 600; }
.field { display: grid; gap: 5px; min-width: 0; font-size: 12px; font-weight: 600; color: var(--muted); }
.field input, .field select { min-height: 40px; border: 1px solid var(--line); background: var(--surface); color: var(--ink); padding: 6px 10px; border-radius: var(--radius-md); font-size: 13.5px; font-weight: 400; width: 100%; min-width: 0; max-width: 100%; box-sizing: border-box; }
.field select { text-overflow: ellipsis; }
.date-field {
  position: relative; display: flex; align-items: center; justify-content: space-between; gap: 8px;
  width: 100%; min-width: 0; min-height: 40px; padding: 6px 10px; box-sizing: border-box;
  border: 1px solid var(--line); border-radius: var(--radius-md);
  background: var(--surface); color: var(--ink); font-size: 13.5px; font-weight: 400; cursor: pointer;
}
.date-field:focus-within { border-color: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent); }
.date-display { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.date-icon { flex: none; color: var(--muted-2); pointer-events: none; }
.field input.native-date-input,
.transfer-date-wrap input.native-date-input {
  position: absolute; inset: 0; width: 100%; height: 100%; min-height: 0; padding: 0; margin: 0;
  border: none; opacity: 0; cursor: pointer;
}
.native-date-input::-webkit-calendar-picker-indicator {
  position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; padding: 0; opacity: 0; cursor: pointer;
}
.composer-grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; min-width: 0; }
.composer-grid-2.single { grid-template-columns: 1fr; }
.composer-funding-row {
  grid-template-columns: minmax(0, 1.45fr) minmax(136px, 1fr);
  align-items: stretch;
}
.composer-funding-row > .field { grid-template-rows: auto 1fr; }
.composer-funding-row :deep(.as-trigger),
.composer-funding-row .date-field { height: 100%; }

/* Transfer layout: amount + date primary row, account cards with subordinate currency controls */
.transfer-primary { display: grid; grid-template-columns: minmax(0, 1.75fr) minmax(142px, 1fr); gap: 10px; align-items: stretch; min-width: 0; }
.transfer-date-card {
  display: flex; flex-direction: column; gap: 3px; min-width: 0; box-sizing: border-box;
  background: var(--subtle); border: 1.5px solid var(--line); border-radius: 20px;
  padding: 14px 12px; font-size: 12px; font-weight: 600; color: var(--muted);
  transition: border-color .15s, background .15s; cursor: pointer;
}
.transfer-date-card:focus-within { border-color: var(--accent); background: var(--surface); }
.transfer-date-wrap {
  position: relative; flex: 1; display: flex; align-items: center; justify-content: space-between; gap: 6px;
  min-width: 0; padding: 2px 0; color: var(--ink); font-size: 14px; font-weight: 600;
}
.transfer-layout { display: grid; gap: 11px; min-width: 0; }
.transfer-accounts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; min-width: 0; }
.transfer-account-card {
  display: grid; gap: 10px; min-width: 0; padding: 12px;
  background: var(--subtle); border: 1px solid var(--line); border-radius: 16px;
}
.transfer-card-head { display: flex; align-items: center; gap: 6px; min-width: 0; }
.transfer-badge {
  flex: none; display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px;
  background: var(--transfer-soft); color: var(--transfer); font-size: 11.5px; font-weight: 700;
}
.transfer-card-note {
  min-width: 0; font-size: 11.5px; font-weight: 500; color: var(--muted-2);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.transfer-field { display: grid; gap: 5px; min-width: 0; font-size: 12px; font-weight: 600; color: var(--muted); }
.transfer-currency-row {
  display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 112px); align-items: center;
  gap: 8px; min-width: 0; padding-top: 9px; border-top: 1px solid var(--line);
}
.transfer-currency-label { font-size: 12px; font-weight: 600; color: var(--muted); }
.transfer-currency-control { min-width: 0; }
.transfer-currency-control :deep(.as-trigger) { min-height: 36px; padding: 4px 8px; border-radius: 10px; font-size: 13px; }
.transfer-currency-control :deep(.as-primary) { font-size: 13px; font-weight: 600; }
.transfer-currency-control :deep(.as-trigger-hint) { font-size: 11px; }
.transfer-fx { margin-top: 0; }

.fx-box, .split-box, .more-panel, .tpl-save-box { display:grid; gap:10px; padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:12px; min-width:0; }
.fx-meta { font-size:13px; color:var(--muted); }
.split-row { display:grid; grid-template-columns:minmax(0,1.4fr) minmax(0,1fr) auto; gap:8px; align-items:center; min-width:0; }
.split-row select, .split-row input { min-height:40px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 8px; border-radius:8px; font-size:14px; min-width:0; max-width:100%; box-sizing:border-box; }
.split-row select { text-overflow:ellipsis; }
.icon-btn { min-height:36px; width:36px; padding:0; color:var(--muted); }
.link-btn { justify-content:flex-start; min-height:36px; padding:4px 6px; font-size:13px; color:var(--accent); }
.more-toggle {
  display: flex; width: 100%; align-items: center; justify-content: space-between; gap: 10px;
  min-height: 48px; padding: 9px 12px; text-align: left; box-sizing: border-box;
  background: var(--surface); color: var(--ink); border: 1px solid var(--line);
  border-radius: var(--radius-md); box-shadow: 0 1px 2px rgba(29, 29, 31, .03);
}
.more-toggle:hover:not(:disabled) { background: var(--subtle); border-color: var(--line-strong); color: var(--ink); }
.more-toggle.open { background: var(--subtle); border-color: var(--line-strong); }
.more-toggle-main { display: inline-flex; align-items: center; gap: 10px; min-width: 0; flex: 1; }
.more-toggle-chevron { flex: none; color: var(--muted); }
.more-toggle-copy { display: grid; gap: 2px; min-width: 0; }
.more-toggle-copy strong { font-size: 13px; font-weight: 600; color: var(--ink); line-height: 1.3; }
.more-toggle-copy small { font-size: 11.5px; font-weight: 400; color: var(--muted-2); line-height: 1.35; }
.payee-wrap { position:relative; }
.payee-list { margin-top:4px; border:1px solid var(--line); background:var(--surface); border-radius:10px; overflow:hidden; }
.payee-list button { width:100%; justify-content:space-between; min-height:36px; padding:6px 10px; border-radius:0; color:var(--ink); font-weight:500; font-size:13px; }
.more-actions { display:flex; flex-wrap:wrap; gap:8px; }
.secondary-btn { border:1px solid var(--line); background:var(--surface); color:var(--ink); font-size:13px; min-height:36px; padding:4px 10px; }
.tpl-checks { display:flex; gap:14px; font-size:13px; color:var(--ink); }
.tpl-checks label { display:flex; align-items:center; gap:6px; }
.warn-hint { font-size:13px; color:var(--warn); background:var(--warn-soft); padding:8px 10px; border-radius:8px; }
.alert-box { padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:12px; font-size:13px; color:var(--muted); display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.keypad-collapse-btn { display:none; }
.keypad-wrap { display:none; flex-shrink: 0; touch-action: none; }
.keypad-wrap.desktop-visible { display:block; padding-bottom: 8px; }
@media(max-width:1279px) { .v5-composer { width:420px; } }
@media(max-width:767px) {
  .desktop-keypad-btn { display:none; }
  .composer-title { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }
  .v5-composer::before { content: ''; width: 36px; height: 4px; border-radius: 999px; background: var(--line-strong); margin: 0 auto; flex-shrink: 0; }
  .composer-head { padding-bottom: 6px; border-bottom: none; gap: 8px; }
  .v5-composer {
    top:auto; width:100%; max-height:94dvh; border-left:none; border-radius:24px 24px 0 0;
    padding:8px 14px 0; gap: 6px;
  }
  .composer-scroll { margin: 0 -14px; padding: 2px 14px 12px; gap: 9px; }
  .composer-grid-2, .composer-funding-row { grid-template-columns: 1fr; }
  .transfer-primary { grid-template-columns:1fr; }
  .transfer-accounts { grid-template-columns:1fr; }
  .transfer-date-card {
    flex-direction: row; align-items: center; justify-content: space-between;
    min-height: 52px; padding: 8px 12px; border-radius: 16px;
  }
  .transfer-date-card > span:first-child { flex: none; }
  .transfer-date-wrap { flex: 0 1 180px; justify-content: flex-end; min-height: 40px; font-size: 16px; }
  .transfer-currency-row { grid-template-columns: minmax(0, 1fr) minmax(0, 132px); }
  .transfer-currency-control :deep(.as-trigger) { min-height: 44px; padding: 6px 10px; font-size: 16px; }
  .transfer-currency-control :deep(.as-primary) { font-size: 16px; }
  .field input, .field select, .split-row input, .split-row select { font-size:16px; min-height:44px; }
  .date-field { min-height: 44px; padding: 6px 12px; font-size: 16px; }
  .keypad-wrap { display:none; }
  .keypad-wrap.mobile-sticky {
    display:block; z-index:2; flex-shrink: 0;
    margin:0 -14px; padding:2px 14px max(14px,env(safe-area-inset-bottom));
    background:var(--surface); border-top:1px solid var(--line);
    box-shadow:0 -10px 24px color-mix(in srgb, var(--bg) 70%, transparent);
  }
  .keypad-collapse-btn {
    display: flex; width: 100%; min-height: 24px; padding: 0; margin-bottom: 4px;
    color: var(--muted-2); background: transparent; border-radius: 8px; touch-action: manipulation;
  }
  .keypad-wrap.mobile-sticky :deep(.keypad) { margin-top: 0; }
  .composer-foot { padding:10px 0 max(16px, env(safe-area-inset-bottom)); }
  .composer-foot .cancel-btn { display: none; }
  .composer-foot .submit-btn { width: 100%; min-height: 44px; font-size: 15px; }
  .composer-foot.mobile-hide { display:none; }
}
</style>
