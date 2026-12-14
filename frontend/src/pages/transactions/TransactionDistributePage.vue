<template>
  <section class="page secondary-page distribute-page">
    <van-nav-bar :title="pageTitle" left-arrow @click-left="goBack">
      <template #right>
        <van-button size="small" type="primary" plain :disabled="!isValid || saving || draftStore.pendingWrite || draftStore.unconfirmed === draft?.mode" :loading="saving" @click="handleNext">
          {{ isLastStep ? '保存' : '下一步' }}
        </van-button>
      </template>
    </van-nav-bar>

    <van-empty v-if="!draft" description="没有可分配的草稿，请返回重新填写">
      <van-button type="primary" @click="router.replace('/transactions/new')">去记账</van-button>
    </van-empty>

    <template v-else>
      <van-cell-group inset class="summary-card">
        <van-cell title="总金额" :value="`${draft.currency} ${formatAmountDisplay(draft.amount)}`" />
        <van-cell title="剩余未分配">
          <template #value>
            <span :class="isZero(remaining) ? 'ok' : 'bad'">{{ formatAmountDisplay(remaining) }}</span>
          </template>
        </van-cell>
      </van-cell-group>

      <van-cell-group inset class="lines-card" :inert="saving || undefined">
        <MoneyInput
          v-for="account in accounts"
          :key="account"
          :label="shortName(account)"
          :model-value="amounts[account] || ''"
          :currency="draft.currency"
          variant="field"
          :allow-negative="draft.amount.trim().startsWith('-')"
          :error="fieldError(account)"
          @update:model-value="onAmountInput(account, $event)"
        />
      </van-cell-group>

      <TransactionWriteStatus :operation="draft.mode" :transaction-id="draft.mode.startsWith('edit:') ? draft.mode.slice(5) : undefined" @resume="error = ''" />
      <van-notice-bar v-if="error" color="var(--bm-expense)" background="var(--bm-danger-soft)">{{ error }}</van-notice-bar>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { accountShortLabel } from '../../utils/accountTree'
import { showSuccessToast } from 'vant'
import { useRoute, useRouter } from 'vue-router'
import type { ApiError } from '../../api/client'
import { transactionsApi } from '../../api/transactions'
import TransactionWriteStatus from '../../components/TransactionWriteStatus.vue'
import MoneyInput from '../../components/MoneyInput.vue'
import {
  sideIsBalanced,
  sideRemaining,
  toCreateRequest,
  useTransactionDraftStore,
  type DistributeSide,
  type DraftLine,
} from '../../stores/transactionDraft'
import {
  addAmounts,
  compareAmount,
  formatAmountDisplay,
  isZero,
  quantizeAmount,
  subAmounts,
} from '../../utils/decimal'

const route = useRoute()
const router = useRouter()
const draftStore = useTransactionDraftStore()
const draft = computed(() => {
  const current = draftStore.draft
  return current?.exchange || current?.readOnly ? null : current
})
const saving = ref(false)
const error = ref('')
const amounts = reactive<Record<string, string>>({})
const manuallyEdited = reactive(new Set<string>())
const submitted = ref(false)

const side = computed<DistributeSide>(() => (route.query.side === 'from' ? 'from' : 'to'))

const accounts = computed(() => {
  if (!draft.value) return [] as string[]
  return side.value === 'from' ? draft.value.fromAccounts : draft.value.toAccounts
})

const pageTitle = computed(() => {
  if (!draft.value) return '分配金额'
  if (side.value === 'to') {
    return draft.value.type === 'transfer' ? '分配转入账户' : '分配分类金额'
  }
  return draft.value.type === 'transfer' ? '分配转出账户' : '分配资金账户'
})

const lines = computed<DraftLine[]>(() =>
  accounts.value.map((account) => ({ account, amount: amounts[account] || '0' })),
)

const remaining = computed(() => {
  if (!draft.value) return '0'
  return sideRemaining(draft.value.amount, lines.value)
})

const isValid = computed(() => {
  if (!draft.value) return false
  return sideIsBalanced(draft.value.amount, lines.value, accounts.value)
    && linesFollowTotalDirection(draft.value.amount, lines.value)
})

const isLastStep = computed(() => {
  if (!draft.value) return true
  if (side.value === 'to' && draft.value.fromAccounts.length > 1) return false
  if (side.value === 'from' && draft.value.toAccounts.length > 1 && route.query.from !== 'to') {
    // if we started from from-side and to still multi and not yet done — after from, need to
  }
  if (side.value === 'from') {
    // when finishing from side, check if to still needs distribute and wasn't done
    if (draft.value.toAccounts.length > 1) {
      const toOk = sideIsBalanced(draft.value.amount, draft.value.toLines, draft.value.toAccounts)
      return toOk
    }
  }
  if (side.value === 'to') {
    if (draft.value.fromAccounts.length > 1) {
      const fromOk = sideIsBalanced(draft.value.amount, draft.value.fromLines, draft.value.fromAccounts)
      return fromOk
    }
  }
  return true
})

function shortName(name: string) {
  return accountShortLabel(name, accounts.value)
}

function fieldError(account: string) {
  if (!submitted.value) return ''
  if (!amounts[account]) return '请输入金额'
  return ''
}

function onAmountInput(account: string, value: string) {
  amounts[account] = value
  manuallyEdited.add(account)
  redistributeUntouched()
}

function initAmounts() {
  if (!draft.value) return
  const existing = side.value === 'from' ? draft.value.fromLines : draft.value.toLines
  const total = draft.value.amount
  const list = accounts.value
  for (const key of Object.keys(amounts)) delete amounts[key]

  const hasAll = list.length > 0 && list.every((a) => existing.some((l) => l.account === a && l.amount))
  if (hasAll) {
    for (const line of existing) amounts[line.account] = line.amount
    return
  }

  if (list.length === 1) {
    const only = list[0]
    if (only) amounts[only] = quantizeAmount(total, 2)
    return
  }

  try {
    const shares = splitAmountEvenly(total, list.length)
    list.forEach((account, index) => { amounts[account] = shares[index] || '' })
  } catch {
    for (const account of list) amounts[account] = ''
  }
}

function amountToCents(value: string): bigint {
  const amount = quantizeAmount(value, 2)
  const negative = amount.startsWith('-')
  const unsigned = negative ? amount.slice(1) : amount
  const [whole = '0', fraction = ''] = unsigned.split('.')
  const cents = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, '0').slice(0, 2) || '0')
  return negative ? -cents : cents
}

function centsToAmount(value: bigint): string {
  const negative = value < 0n
  const unsigned = negative ? -value : value
  const whole = unsigned / 100n
  const fraction = (unsigned % 100n).toString().padStart(2, '0')
  return `${negative ? '-' : ''}${whole}.${fraction}`
}

function splitAmountEvenly(total: string, count: number): string[] {
  if (count <= 0) return []
  const totalCents = amountToCents(total)
  const base = totalCents / BigInt(count)
  let used = 0n
  return Array.from({ length: count }, (_, index) => {
    const share = index === count - 1 ? totalCents - used : base
    used += share
    return centsToAmount(share)
  })
}

function linesFollowTotalDirection(total: string, currentLines: DraftLine[]): boolean {
  try {
    const totalDirection = compareAmount(total, '0')
    return totalDirection !== 0
      && currentLines.every((line) => compareAmount(line.amount || '0', '0') === totalDirection)
  } catch {
    return false
  }
}

function clearUntouched(accountsToClear: string[]) {
  for (const account of accountsToClear) amounts[account] = ''
}

function redistributeUntouched() {
  if (!draft.value) return
  const untouched = accounts.value.filter((account) => !manuallyEdited.has(account))
  if (!untouched.length) return

  try {
    const lockedValues = accounts.value
      .filter((account) => manuallyEdited.has(account))
      .map((account) => amounts[account] || '0')
    const lockedTotal = lockedValues.length ? addAmounts(...lockedValues) : '0'
    const total = quantizeAmount(draft.value.amount, 2)
    const remainingForUntouched = quantizeAmount(subAmounts(total, lockedTotal), 2)
    const totalDirection = compareAmount(total, '0')
    const remainingDirection = compareAmount(remainingForUntouched, '0')

    if (remainingDirection === 0 || remainingDirection !== totalDirection) {
      clearUntouched(untouched)
      return
    }

    const shares = splitAmountEvenly(remainingForUntouched, untouched.length)
    untouched.forEach((account, index) => { amounts[account] = shares[index] || '' })
  } catch {
    clearUntouched(untouched)
  }
}

function persistSide() {
  if (!draft.value) return
  draftStore.setSideLines(side.value, lines.value)
}

function goBack() {
  router.back()
}

async function handleNext() {
  if (draftStore.pendingWrite || draftStore.unconfirmed === draft.value?.mode) return
  submitted.value = true
  error.value = ''
  if (!draft.value || !isValid.value) return
  persistSide()

  if (!isLastStep.value) {
    const nextSide: DistributeSide = side.value === 'to' ? 'from' : 'to'
    await router.replace({ path: '/transactions/distribute', query: { side: nextSide, from: side.value } })
    return
  }

  // Ensure single sides get lines
  const d = draftStore.draft!
  if (d.fromAccounts.length === 1 && !d.fromLines.length) {
    const fromAccount = d.fromAccounts[0]
    if (fromAccount) draftStore.setSideLines('from', [{ account: fromAccount, amount: d.amount }])
  }
  if (d.toAccounts.length === 1 && !d.toLines.length) {
    const toAccount = d.toAccounts[0]
    if (toAccount) draftStore.setSideLines('to', [{ account: toAccount, amount: d.amount }])
  }

  const payload = toCreateRequest(draftStore.draft!)
  saving.value = true
  draftStore.pendingWrite = true
  try {
    if (d.mode.startsWith('edit:')) {
      const id = d.mode.slice('edit:'.length)
      await transactionsApi.updateTransaction(id, payload)
      draftStore.clear()
      draftStore.pendingWrite = false
      await router.replace(`/transactions/${id}`)
    } else {
      await transactionsApi.createTransaction(payload)
      draftStore.clear()
      showSuccessToast('已保存，可继续记账')
      draftStore.pendingWrite = false
      await router.replace('/transactions/new')
    }
  } catch (reason) {
    const failure = reason as ApiError
    if (failure.code === 'TRANSACTION_RESULT_UNCONFIRMED') draftStore.unconfirmed = d.mode
    error.value = failure.code === 'REQUEST_CANCELED' ? '已取消等待，请核对交易记录后再操作' : failure.message || '保存失败'
  } finally {
    saving.value = false
    draftStore.pendingWrite = false
  }
}

watch(
  () => [draft.value?.mode, side.value, accounts.value.join('|')],
  () => {
    manuallyEdited.clear()
    initAmounts()
  },
  { immediate: true },
)
</script>

<style scoped>
.summary-card, .lines-card { margin-top: 12px; }
.ok { color: var(--van-success-color, #07c160); font-weight: 700; }
.bad { color: var(--bm-expense, #ee0a24); font-weight: 700; }
</style>
