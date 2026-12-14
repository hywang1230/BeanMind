<template>
  <van-notice-bar v-if="readOnly" wrapable text="复杂分录仅支持查看，请返回详情核对原始金额和价格。" />
  <van-form v-else class="transaction-form" :inert="loading || undefined" @submit.prevent>
    <van-cell-group inset class="transaction-form-card">
      <van-field name="type" label="类型">
        <template #input>
          <van-radio-group v-model="form.type" direction="horizontal" @update:model-value="onTypeChange">
            <van-radio name="expense">支出</van-radio>
            <van-radio name="income">收入</van-radio>
            <van-radio name="transfer">转账</van-radio>
          </van-radio-group>
        </template>
      </van-field>

      <DatePickerField v-model="form.date" label="日期" />

      <AccountPicker
        :model-value="''"
        :label="fromLabel"
        :accounts="pickerAccounts"
        :prefixes="fromPrefixes"
        :as-of-date="form.date"
        :active-only="true"
        :include-accounts="form.fromAccounts"
        :selected-accounts="form.fromAccounts"
        :transaction-type="form.type"
        @update:model-value="addAccount('from', $event)"
        @remove="removeAccount('from', $event)"
      />

      <AccountPicker
        :model-value="''"
        :label="toLabel"
        :accounts="pickerAccounts"
        :prefixes="toPrefixes"
        :as-of-date="form.date"
        :active-only="true"
        :include-accounts="form.toAccounts"
        :selected-accounts="form.toAccounts"
        :transaction-type="form.type"
        @update:model-value="addAccount('to', $event)"
        @remove="removeAccount('to', $event)"
      />

      <SelectPickerField v-model="form.currency" :label="separateCurrencies ? '转出币种' : '币种'"
        :options="currencyOptions" :placeholder="currencyPlaceholder" :error="currencyError" />
      <SelectPickerField v-if="separateCurrencies" v-model="form.toCurrency" label="转入币种"
        :options="toOptions" placeholder="请选择转入币种" />
      <MoneyInput v-model="form.amount" :currency="form.currency" :error="amountError"
        :label="cross ? '转出本金' : '金额'" :allow-negative="!cross" :exact="cross" />
      <template v-if="cross">
        <MoneyInput v-model="form.toAmount" label="转入金额" :currency="form.toCurrency" exact :allow-negative="false"
          :error="submitted && !positiveDecimal(form.toAmount) ? '请输入正数转入金额' : ''" />
        <van-cell title="汇率" :value="rate ? `1 ${form.toCurrency} = ${rate} ${form.currency}` : '待输入金额'" />
        <MoneyInput v-model="form.fee" label="手续费（另扣）" variant="field" :currency="form.currency" exact
          :error="validFee(form.fee) ? '' : '请输入非负手续费'" />
        <AccountPicker v-if="hasFee" v-model="form.feeAccount" label="手续费账户" :accounts="pickerAccounts"
          :prefixes="['Expenses']" :as-of-date="form.date" :currency="form.currency" active-only />
        <van-notice-bar v-if="hasFee && !feeAllowed" wrapable text="请选择支持转出币种的已有支出账户" />
        <van-cell title="合计扣款" class="debit" :value="total ? total + ' ' + form.currency : '—'" />
      </template>

      <van-field
        v-model="form.payee"
        label="交易方"
        placeholder="选择或输入"
        clearable
      >
        <template #right-icon>
          <button type="button" class="field-action" aria-label="选择交易方" @click.stop="openPayeePicker">
            <van-icon name="arrow" />
          </button>
        </template>
      </van-field>
      <van-field v-model="form.description" label="备注" placeholder="可选" clearable />

      <van-cell v-if="needsDistribute" title="分配状态" :value="distributeHint" />
    </van-cell-group>

    <div class="transaction-submit">
      <van-button block type="primary" native-type="button" :loading="loading" :disabled="disabled || loading" @click="onPrimary">
        {{ primaryLabel }}
      </van-button>
    </div>

    <van-popup v-model:show="showPayeePicker" position="bottom" round :style="{ maxHeight: '70%' }">
      <div class="payee-panel">
        <header class="payee-header">
          <strong>选择交易方</strong>
          <button type="button" class="field-action payee-close" @click="showPayeePicker = false">关闭</button>
        </header>
        <van-search v-model="payeeKeyword" placeholder="搜索历史交易方" shape="round" />
        <van-cell
          v-if="payeeKeyword.trim() && !filteredPayees.includes(payeeKeyword.trim())"
          :title="`使用「${payeeKeyword.trim()}」`"
          is-link
          @click="selectPayee(payeeKeyword.trim())"
        />
        <van-cell
          v-for="payee in filteredPayees"
          :key="payee"
          :title="payee"
          clickable
          @click="selectPayee(payee)"
        />
        <van-empty v-if="!filteredPayees.length && !payeeKeyword.trim()" description="暂无历史交易方，可直接输入" />
      </div>
    </van-popup>
  </van-form>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'
import { accountsApi, type Account } from '../api/accounts'
import { transactionsApi, type CreateTransactionRequest, type Transaction } from '../api/transactions'
import {
  draftFromTransaction,
  draftNeedsDistribute,
  sideIsBalanced,
  toCreateRequest,
  useTransactionDraftStore,
  type TransactionDraft,
  type TransactionType,
} from '../stores/transactionDraft'
import { isValidAmount } from '../utils/decimal'
import { debit, exchangeRate, positiveDecimal, validFee } from '../utils/transfer'
import AccountPicker from './AccountPicker.vue'
import DatePickerField from './DatePickerField.vue'
import MoneyInput from './MoneyInput.vue'
import SelectPickerField from './SelectPickerField.vue'
import { currenciesApi } from '../api/currencies'
import type { ApiError } from '../api/client'

const props = defineProps<{
  initial?: Transaction | null
  loading?: boolean
  disabled?: boolean
  mode?: 'create' | 'edit'
}>()

const emit = defineEmits<{
  (event: 'submit', value: CreateTransactionRequest): void
}>()

const router = useRouter()
const draftStore = useTransactionDraftStore()
const accounts = ref<Account[]>([])
const payees = ref<string[]>([])
const submitted = ref(false)
const showPayeePicker = ref(false)
const payeeKeyword = ref('')

const readOnly = ref(false)
const emptyExchange = { toCurrency: '', toAmount: '', fee: '', feeAccount: '' }
const form = reactive({
  ...emptyExchange,
  type: 'expense' as TransactionType,
  date: new Date().toISOString().slice(0, 10),
  payee: '',
  description: '',
  currency: 'CNY',
  amount: '',
  fromAccounts: [] as string[],
  toAccounts: [] as string[],
})

const amountError = computed(() => {
  if (!submitted.value && !form.amount) return ''
  if (cross.value) return positiveDecimal(form.amount) ? '' : '请输入正数转出本金'
  if (!isValidAmount(form.amount, { allowZero: false, allowNegative: true })) return '请输入有效金额'
  return ''
})

const fromLabel = computed(() => (form.type === 'transfer' ? '转出账户' : '资金账户'))
const toLabel = computed(() => {
  if (form.type === 'transfer') return '转入账户'
  if (form.type === 'income') return '收入分类'
  return '支出分类'
})

const fromPrefixes = computed(() => {
  if (form.type === 'transfer') return ['Assets', 'Liabilities']
  return ['Assets', 'Liabilities']
})
const toPrefixes = computed(() => {
  if (form.type === 'expense') return ['Expenses']
  if (form.type === 'income') return ['Income']
  return ['Assets', 'Liabilities']
})

const needsDistribute = computed(() => form.fromAccounts.length > 1 || form.toAccounts.length > 1)
const primaryLabel = computed(() => (needsDistribute.value ? '下一步：分配金额' : '保存'))

const distributeHint = computed(() => {
  const parts: string[] = []
  if (form.fromAccounts.length > 1) parts.push(`${form.fromAccounts.length} 个资金账户`)
  if (form.toAccounts.length > 1) parts.push(`${form.toAccounts.length} 个分类/转入`)
  return parts.join(' · ') || '需分配'
})

const pickerAccounts = computed(() => accounts.value)

// 可选币种 = 目录启用 ∩ 账户声明（账户未声明时取目录启用全集）
const catalogCurrencies = ref<string[]>([])
const currencyCatalogError = ref('')

const accountMap = computed(() => {
  const map = new Map<string, Account>()
  const walk = (nodes: Account[]) => {
    for (const node of nodes) {
      map.set(node.name, node)
      if (node.children?.length) walk(node.children)
    }
  }
  walk(accounts.value)
  return map
})

const fundingAccountNames = computed(() => {
  if (form.type === 'transfer') {
    return [...form.fromAccounts, ...form.toAccounts]
  }
  return [...form.fromAccounts]
})

const paired = computed(() => form.type === 'transfer' && form.fromAccounts.length === 1 && form.toAccounts.length === 1)
function supportedBy(names: string[]) {
  if (!names.length) return []
  return catalogCurrencies.value.filter(code => names.every(name => {
    const account = accountMap.value.get(name)
    return account && (!account.currencies?.length || account.currencies.includes(code))
  }))
}
const availableCurrencies = computed(() => {
  if (form.type === 'transfer') return supportedBy(paired.value ? form.fromAccounts : fundingAccountNames.value)
  const declared = fundingAccountNames.value.map(name => accountMap.value.get(name)?.currencies)
  if (!declared.length) return []
  const codes = catalogCurrencies.value.filter(code => declared.some(list => !list?.length || list.includes(code)))
  return codes.length ? codes : catalogCurrencies.value
})
const toCodes = computed(() => supportedBy(form.toAccounts))
const toOptions = computed(() => toCodes.value.map(value => ({ text: value, value })))
const cross = computed(() => paired.value && !!form.toCurrency && form.currency !== form.toCurrency)
const separateCurrencies = computed(() => paired.value && (cross.value || availableCurrencies.value.length > 1 || toCodes.value.length > 1))
const rate = computed(() => exchangeRate(form.amount, form.toAmount))
const total = computed(() => positiveDecimal(form.amount) && validFee(form.fee) ? debit(form.amount, form.fee) : '')
const hasFee = computed(() => positiveDecimal(form.fee))
const feeAllowed = computed(() => {
  const account = accountMap.value.get(form.feeAccount)
  return account && account.name.startsWith('Expenses:') && account.is_active !== false
    && (!account.open_date || account.open_date.slice(0, 10) <= form.date)
    && (!account.close_date || account.close_date.slice(0, 10) > form.date)
    && supportedBy([account.name]).includes(form.currency)
})

async function loadCurrencyCatalog() {
  currencyCatalogError.value = ''
  try {
    catalogCurrencies.value = await currenciesApi.listEnabledCodes()
  } catch (reason) {
    catalogCurrencies.value = []
    currencyCatalogError.value = (reason as ApiError).message || '币种目录加载失败'
  }
}

const currencyOptions = computed(() =>
  availableCurrencies.value.map((currency) => ({ text: currency, value: currency })),
)

const currencyPlaceholder = computed(() =>
  fundingAccountNames.value.length ? '请选择币种' : '请先选择资金账户',
)

const currencyError = computed(() => {
  if (currencyCatalogError.value) return currencyCatalogError.value
  if (form.type === 'transfer' && fundingAccountNames.value.length && catalogCurrencies.value.length) {
    if (!availableCurrencies.value.length || (paired.value && !toCodes.value.length)) return '账户无可用币种，多账户转账须使用共同币种'
    if (paired.value && !toCodes.value.includes(form.toCurrency)) return '转入币种不可用'
  }
  if (!submitted.value) return ''
  if (!fundingAccountNames.value.length) return '请先选择资金账户'
  if (!catalogCurrencies.value.length) return '暂无可用币种'
  if (!form.currency) return '请选择币种'
  if (availableCurrencies.value.length && !availableCurrencies.value.includes(form.currency)) {
    return '币种不在可选范围内'
  }
  return ''
})

const filteredPayees = computed(() => {
  const keyword = payeeKeyword.value.trim().toLowerCase()
  if (!keyword) return payees.value
  return payees.value.filter((payee) => payee.toLowerCase().includes(keyword))
})

function syncCurrencyFromAccounts() {
  const options = availableCurrencies.value
  Object.assign(form, emptyExchange)
  if (paired.value) {
    const common = options.filter(code => toCodes.value.includes(code))
    const choices = common.length ? common : options
    if (!choices.includes(form.currency)) form.currency = choices[0] || ''
    form.toCurrency = common.length ? form.currency : toCodes.value[0] || ''
    return
  }
  if (!options.length) return
  if (!options.includes(form.currency)) {
    form.currency = options.includes('CNY') ? 'CNY' : options[0]!
  }
}

function currentDraftSnapshot(): TransactionDraft {
  const mode =
    props.mode === 'edit' && props.initial?.id
      ? (`edit:${props.initial.id}` as const)
      : 'create'
  const existing = draftStore.draft
  return {
    mode,
    type: form.type,
    date: form.date,
    payee: form.payee,
    description: form.description,
    currency: form.currency || 'CNY',
    amount: form.amount,
    exchange: cross.value ? {
      toCurrency: form.toCurrency, toAmount: form.toAmount, fee: form.fee,
      feeAccount: hasFee.value ? form.feeAccount : '',
    } : undefined,
    fromAccounts: [...form.fromAccounts],
    toAccounts: [...form.toAccounts],
    fromLines: existing?.mode === mode ? existing.fromLines : [],
    toLines: existing?.mode === mode ? existing.toLines : [],
  }
}

function applyDraft(draft: TransactionDraft) {
  readOnly.value = !!draft.readOnly
  Object.assign(form, emptyExchange, draft.exchange || {})
  form.type = draft.type
  form.date = draft.date
  form.payee = draft.payee
  form.description = draft.description
  form.currency = draft.currency
  if (!draft.exchange && draft.type === 'transfer') form.toCurrency = draft.currency
  form.amount = draft.amount
  form.fromAccounts = [...draft.fromAccounts]
  form.toAccounts = [...draft.toAccounts]
}

function loadInitial(transaction: Transaction | null | undefined) {
  if (!transaction) return
  const saved = draftFromTransaction(transaction)
  const draft = !saved.readOnly && draftStore.draft?.mode === saved.mode ? draftStore.draft : saved
  draftStore.setDraft(draft)
  applyDraft(draft)
}

function onTypeChange() {
  Object.assign(form, emptyExchange)
  form.fromAccounts = []
  form.toAccounts = []
  if (draftStore.draft) {
    draftStore.updateDraft({
      type: form.type,
      exchange: undefined,
      fromAccounts: [],
      toAccounts: [],
      fromLines: [],
      toLines: [],
    })
  }
}

function addAccount(side: 'from' | 'to', name: string) {
  if (!name) return
  const list = side === 'from' ? form.fromAccounts : form.toAccounts
  if (list.includes(name)) return
  if (cross.value) {
    showToast('跨币种转账每侧限一个账户，请先移除原账户')
    return
  }
  list.push(name)
  syncCurrencyFromAccounts()
}

function removeAccount(side: 'from' | 'to', name: string) {
  if (side === 'from') form.fromAccounts = form.fromAccounts.filter((item) => item !== name)
  else form.toAccounts = form.toAccounts.filter((item) => item !== name)
  if (draftStore.draft) {
    if (side === 'from') {
      draftStore.updateDraft({
        fromAccounts: form.fromAccounts,
        fromLines: draftStore.draft.fromLines.filter((l) => l.account !== name),
      })
    } else {
      draftStore.updateDraft({
        toAccounts: form.toAccounts,
        toLines: draftStore.draft.toLines.filter((l) => l.account !== name),
      })
    }
  }
  syncCurrencyFromAccounts()
}

function openPayeePicker() {
  payeeKeyword.value = form.payee
  showPayeePicker.value = true
}

function selectPayee(payee: string) {
  form.payee = payee
  showPayeePicker.value = false
  payeeKeyword.value = ''
}

function validateBase(): boolean {
  submitted.value = true
  if (readOnly.value || amountError.value) return false
  if (cross.value && (!rate.value || !validFee(form.fee) || (hasFee.value && !feeAllowed.value))) return false
  if (currencyError.value) return false
  if (!form.fromAccounts.length || !form.toAccounts.length) return false
  return true
}

function onPrimary() {
  if (props.loading || props.disabled) return
  if (!validateBase()) return
  const draft = currentDraftSnapshot()
  draftStore.setDraft(draft)

  if (draftNeedsDistribute(draft)) {
    // Prefer category/to side first when multi, else from.
    const firstSide = draft.toAccounts.length > 1 ? 'to' : 'from'
    router.push({ path: '/transactions/distribute', query: { side: firstSide } })
    return
  }

  // Single accounts: lines from amount
  const fromAccount = draft.fromAccounts[0]
  const toAccount = draft.toAccounts[0]
  if (!fromAccount || !toAccount) return
  const ready: TransactionDraft = {
    ...draft,
    fromLines: [{ account: fromAccount, amount: draft.amount }],
    toLines: [{ account: toAccount, amount: draft.exchange?.toAmount || draft.amount }],
  }
  draftStore.setDraft(ready)
  emit('submit', toCreateRequest(ready))
}

// When returning from distribute with balanced multi draft, parent may call submit via prop watch — expose method.
function trySubmitFromDraft() {
  if (props.loading || props.disabled) return false
  const draft = draftStore.draft
  if (!draft || draft.readOnly || readOnly.value) return false
  applyDraft(draft)
  if (draft.exchange && (!cross.value || !validateBase())) return false
  if (!draftNeedsDistribute(draft)) {
    const fromAccount = draft.fromAccounts[0]
    const toAccount = draft.toAccounts[0]
    if (!fromAccount || !toAccount) return false
    emit('submit', toCreateRequest({
      ...draft,
      fromLines: draft.fromLines.length ? draft.fromLines : [{ account: fromAccount, amount: draft.amount }],
      toLines: draft.toLines.length ? draft.toLines : [{ account: toAccount, amount: draft.amount }],
    }))
    return true
  }
  const fromOk = draft.fromAccounts.length <= 1 || sideIsBalanced(draft.amount, draft.fromLines, draft.fromAccounts)
  const toOk = draft.toAccounts.length <= 1 || sideIsBalanced(draft.amount, draft.toLines, draft.toAccounts)
  if (fromOk && toOk) {
    emit('submit', toCreateRequest(draft))
    return true
  }
  return false
}

/** After successful create: keep type/date/funding account for continuous entry. */
function resetForNextEntry(options?: { lastPayee?: string }) {
  submitted.value = false
  Object.assign(form, emptyExchange)
  form.amount = ''
  form.payee = ''
  form.description = ''
  form.toAccounts = []
  const lastPayee = options?.lastPayee?.trim()
  if (lastPayee && !payees.value.includes(lastPayee)) {
    payees.value = [lastPayee, ...payees.value]
  }
}

defineExpose({ trySubmitFromDraft, resetForNextEntry })

watch(() => props.initial, loadInitial, { immediate: true })
watch(cross, enabled => {
  if (!enabled) Object.assign(form, { toAmount: '', fee: '', feeAccount: '' })
})
watch(form, () => {
  if (readOnly.value || props.loading || draftStore.pendingWrite) return
  if (!cross.value && !draftStore.draft?.exchange) return
  const snapshot = currentDraftSnapshot()
  if (!cross.value && draftStore.draft?.mode !== snapshot.mode) return
  // The single-account amounts are authoritative. Never reuse old split allocations.
  draftStore.setDraft({
    ...snapshot,
    fromLines: snapshot.exchange ? [{ account: snapshot.fromAccounts[0]!, amount: snapshot.amount }] : [],
    toLines: snapshot.exchange ? [{ account: snapshot.toAccounts[0]!, amount: snapshot.exchange.toAmount }] : [],
  })
})

onMounted(async () => {
  const [loadedAccounts, loadedPayees] = await Promise.all([
    accountsApi.getAccounts(),
    transactionsApi.getPayees().catch(() => [] as string[]),
    loadCurrencyCatalog(),
  ])
  accounts.value = loadedAccounts
  payees.value = loadedPayees
  // Restore in-progress draft for create mode when returning from distribute without submit.
  if (!props.initial && draftStore.draft?.mode === 'create') {
    applyDraft(draftStore.draft)
  } else if (!props.initial) {
    syncCurrencyFromAccounts()
  }
})
</script>

<style scoped>
.debit :deep(.van-cell__value) { color: var(--bm-text); font-weight: 700; }
.transaction-form-card { margin-top: 8px; }
.transaction-form :deep(.van-cell) { min-height: 54px; align-items: center; }
.transaction-form :deep(.van-field__label) { color: var(--bm-muted); }
.transaction-submit { display: block; box-sizing: border-box; margin: 20px 0 16px; width: 100%; }
.transaction-submit :deep(.van-button) { display: block; box-sizing: border-box; width: 100%; height: 48px; font-size: 16px; font-weight: 700; }
.field-action {
  display: inline-grid;
  padding: 4px;
  place-items: center;
  border: 0;
  background: transparent;
  color: var(--bm-muted);
  font-size: 16px;
}
.payee-panel { padding-bottom: 16px; }
.payee-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 16px 8px;
  color: var(--bm-text);
}
.payee-close { color: var(--bm-primary); font-size: 14px; }
</style>
