<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BookmarkPlus, Code2, Copy, Eye, Pencil, RotateCcw, ShieldAlert, Trash2, X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { addAmounts, compareAmount, isPositive, subAmounts } from '../utils/decimal'
import { accountSelectOption, accountSelectOptions, type AccountList } from './accounts'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import { usePreferences } from './preferences'
import { useOperation } from './useOperation'
import {
  activeByRoot,
  TX_KIND_LABELS,
  txPrimaryAmount,
  txToPresetTemplate,
  type TemplateRecord,
  type TransactionDetail,
} from './transactions'

const props = defineProps<{
  txId: string | null
  initialEdit?: boolean
}>()
const emit = defineEmits<{
  close: []
  select: [txId: string]
  changed: []
  duplicate: [preset: TemplateRecord]
  templateSaved: []
  lock: [locked: boolean]
}>()

const prefs = usePreferences()
const { phase, errorCode, reset, submit, check, checking } = useOperation()
const detail = ref<TransactionDetail | null>(null)
const loading = ref(false)
const loadError = ref(false)
const accountsData = ref<AccountList | null>(null)

const panelMode = ref<'view' | 'edit' | 'refund' | 'delete'>('view')
const notice = ref('')
const showSource = ref(false)
const revealSourcePrivate = ref(false)
const sourceSlice = ref<{ source_file: string; source_lineno: number; source_endline: number; content: string } | null>(null)
const sourceError = ref('')

// Edit state
const editDay = ref('')
const editFlag = ref<'*' | '!'>('*')
const editPayee = ref('')
const editNarration = ref('')
const editPostings = ref<Array<{ account: string; amount: string; currency: string; total_price?: string | null; price_currency?: string | null }>>([])

// Refund state
const localToday = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const refundDay = ref(localToday())
const refundAmount = ref('')
const refundExpenseAccount = ref('')
const refundReceivedAccount = ref('')
const refundNarration = ref('')
const confirmOverLimit = ref(false)

// Save as template inline
const showSaveTpl = ref(false)
const tplName = ref('')
const savingTpl = ref(false)

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
const isConflict = computed(() => /OPTIMISTIC_LOCK_CONFLICT|LEDGER_WRITE_CONFLICT|HTTP_409/.test(errorCode.value))
const isComplexErr = computed(() => /COMPLEX_TRANSACTION_READONLY/.test(errorCode.value))
watch(locked, val => emit('lock', val), { flush: 'sync' })

const activeFunding = computed(() => activeByRoot(accountsData.value?.accounts ?? [], ['Assets', 'Liabilities']))
const activeAll = computed(() => (accountsData.value?.accounts ?? []).filter(a => a.active))
const flagOptions: SelectOption[] = [
  { value: '*', label: '已核对 (*)' },
  { value: '!', label: '待核对 (!)' },
]
const refundReceivedOptions = computed(() => accountSelectOptions(activeFunding.value))

const expensePostings = computed(() =>
  (detail.value?.postings ?? []).filter(p => p.root_type === 'Expenses' && isPositive(p.amount)),
)
const refundExpenseOptions = computed<SelectOption[]>(() => {
  const seen = new Set<string>()
  const list: SelectOption[] = []
  for (const p of expensePostings.value) {
    if (seen.has(p.account)) continue
    seen.add(p.account)
    const base = accountSelectOption({ name: p.account, alias: p.account_alias, kind: 'expense' })
    const hint = [base.hint, `${p.amount} ${p.currency}`].filter(Boolean).join(' · ')
    list.push({ ...base, hint })
  }
  return list
})

function postingAccountOptions(current: string): SelectOption[] {
  const options = accountSelectOptions(activeAll.value)
  if (!current || activeAll.value.some(a => a.name === current)) return options
  const known = accountsData.value?.accounts.find(a => a.name === current)
  if (known) {
    const base = accountSelectOption(known)
    return [{ ...base, hint: base.hint ? `${base.hint} · 已停用` : '已停用' }, ...options]
  }
  return [
    { value: current, label: current.split(':').pop() || current, hint: '不在当前可用账户中', keywords: current },
    ...options,
  ]
}
const canRefund = computed(() => !!detail.value && !detail.value.is_complex && expensePostings.value.length > 0 && detail.value.tx_kind !== 'refund')

const refundCurrency = computed(() => {
  const chosen = expensePostings.value.find(p => p.account === refundExpenseAccount.value) ?? expensePostings.value[0]
  return chosen?.currency ?? 'CNY'
})
const refundOriginalTotal = computed(() => {
  const acc = refundExpenseAccount.value || expensePostings.value[0]?.account
  const curr = refundCurrency.value
  return expensePostings.value
    .filter(p => p.account === acc && p.currency === curr)
    .reduce((sum, p) => addAmounts(sum, p.amount), '0')
})
const refundAlready = computed(() => {
  const acc = refundExpenseAccount.value || expensePostings.value[0]?.account
  const curr = refundCurrency.value
  let total = '0'
  for (const r of detail.value?.refunds ?? []) {
    for (const p of r.postings) {
      if (p.account === acc && p.currency === curr && p.amount.startsWith('-')) {
        total = addAmounts(total, p.amount.slice(1))
      }
    }
  }
  return total
})
const refundRemaining = computed(() => {
  const diff = subAmounts(refundOriginalTotal.value, refundAlready.value)
  return diff.startsWith('-') ? '0' : diff
})
const isOverLimit = computed(() => {
  if (!isPositive(refundAmount.value) || !isPositive(refundOriginalTotal.value)) return false
  return compareAmount(addAmounts(refundAlready.value, refundAmount.value), refundOriginalTotal.value) > 0
})

let reqSeq = 0
async function loadDetail(id: string) {
  const seq = ++reqSeq
  loading.value = true
  loadError.value = false
  notice.value = ''
  panelMode.value = 'view'
  showSaveTpl.value = false
  showSource.value = false
  revealSourcePrivate.value = false
  sourceSlice.value = null
  sourceError.value = ''
  reset()
  try {
    const res = await fetch(`/api/v1/transactions/${encodeURIComponent(id)}`, { cache: 'no-store' })
    if (!res.ok) throw new Error()
    const data: TransactionDetail = await res.json()
    if (seq !== reqSeq) return
    detail.value = data
    if (props.initialEdit && !data.is_complex) {
      openEdit()
    }
  } catch {
    if (seq === reqSeq) loadError.value = true
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

async function loadAccounts(day: string) {
  try {
    const res = await fetch(`/api/v1/accounts?day=${encodeURIComponent(day)}`, { cache: 'no-store' })
    if (res.ok) accountsData.value = await res.json()
  } catch { /* ignore */ }
}

watch(() => props.txId, id => {
  if (id) loadDetail(id)
  else {
    detail.value = null
    panelMode.value = 'view'
  }
}, { immediate: true })

watch(editDay, day => { if (panelMode.value === 'edit' && day) loadAccounts(day) })
watch(refundDay, day => { if (panelMode.value === 'refund' && day) loadAccounts(day) })

watch(phase, state => {
  if (state !== 'completed') return
  const wasDelete = panelMode.value === 'delete'
  const currentId = detail.value?.id
  reset()
  emit('changed')
  if (wasDelete) {
    emit('close')
  } else if (currentId) {
    notice.value = panelMode.value === 'refund' ? '已记录退款冲销' : '已保存修改'
    loadDetail(currentId)
  }
})

function openEdit() {
  const d = detail.value
  if (!d || d.is_complex || locked.value) return
  reset()
  editDay.value = d.tx_date
  editFlag.value = d.flag === '!' ? '!' : '*'
  editPayee.value = d.payee ?? ''
  editNarration.value = d.narration
  editPostings.value = d.postings.map(p => ({
    account: p.account,
    amount: p.amount,
    currency: p.currency,
    total_price: p.total_price,
    price_currency: p.price_currency,
  }))
  panelMode.value = 'edit'
  loadAccounts(d.tx_date)
}

function openRefund() {
  const d = detail.value
  if (!d || !canRefund.value || locked.value) return
  reset()
  refundDay.value = localToday()
  refundExpenseAccount.value = expensePostings.value[0]?.account ?? ''
  const origFunding = d.postings.find(p => (p.root_type === 'Assets' || p.root_type === 'Liabilities') && p.amount.startsWith('-'))
  refundReceivedAccount.value = origFunding?.account ?? ''
  refundAmount.value = isPositive(refundRemaining.value) ? refundRemaining.value : ''
  refundNarration.value = `退款：${d.narration || d.payee || ''}`.trim()
  confirmOverLimit.value = false
  panelMode.value = 'refund'
  loadAccounts(refundDay.value)
}

function submitEdit() {
  const d = detail.value
  if (!d || locked.value || isConflict.value) return
  submit(
    `/api/v1/transactions/${encodeURIComponent(d.id)}`,
    {
      day: editDay.value,
      flag: editFlag.value,
      payee: editPayee.value.trim() || null,
      narration: editNarration.value.trim(),
      tags: d.tags,
      links: d.links,
      tx_kind: d.tx_kind,
      postings: editPostings.value.map(p => ({
        account: p.account,
        amount: p.amount.trim(),
        currency: p.currency,
        ...(p.total_price ? { total_price: p.total_price, price_currency: p.price_currency } : {}),
      })),
    },
    { method: 'PUT', ifMatch: d.content_hash },
  )
}

function submitRefund() {
  const d = detail.value
  if (!d || locked.value || !isPositive(refundAmount.value)) return
  if (isOverLimit.value && !confirmOverLimit.value) return
  submit(`/api/v1/transactions/${encodeURIComponent(d.id)}/refund`, {
    day: refundDay.value,
    amount: refundAmount.value.trim(),
    expense_account: refundExpenseAccount.value || null,
    received_account: refundReceivedAccount.value || null,
    narration: refundNarration.value.trim(),
    confirm_over_limit: confirmOverLimit.value,
  })
}

function confirmDelete() {
  const d = detail.value
  if (!d || locked.value) return
  submit(`/api/v1/transactions/${encodeURIComponent(d.id)}`, {}, { method: 'DELETE', ifMatch: d.content_hash })
}

async function saveAsTemplate() {
  const d = detail.value
  if (!d || savingTpl.value || !tplName.value.trim()) return
  savingTpl.value = true
  try {
    const preset = txToPresetTemplate(d)
    const res = await fetch('/api/v1/templates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: tplName.value.trim(),
        tx_kind: preset.tx_kind,
        is_pinned: true,
        payload: preset.payload,
      }),
    })
    if (!res.ok) throw new Error()
    showSaveTpl.value = false
    tplName.value = ''
    notice.value = '已保存为快捷模板'
    emit('templateSaved')
  } catch {
    notice.value = '保存模板失败'
  } finally {
    savingTpl.value = false
  }
}

async function toggleSourcePreview() {
  if (!detail.value) return
  showSource.value = !showSource.value
  if (!showSource.value || sourceSlice.value) return
  sourceError.value = ''
  const res = await fetch(`/api/v1/transactions/${encodeURIComponent(detail.value.id)}/source`, { cache: 'no-store' })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    sourceError.value = err.code === 'SOURCE_DRIFT_DETECTED'
      ? '检测到账本文件在投影后被外部修改，为防读错行已拒绝读取，请先重建投影。'
      : '暂时无法读取源码切片。'
    return
  }
  sourceSlice.value = await res.json()
}

function close() {
  if (locked.value) return
  emit('close')
}
</script>

<template>
  <DialogRoot :open="!!txId" @update:open="val => { if (!val) close() }">
    <DialogOverlay class="v5-shade" />
    <DialogContent class="v5-detail-drawer">
      <header class="drawer-head">
        <DialogTitle>
          {{ panelMode === 'edit' ? '编辑交易' : panelMode === 'refund' ? '记录退款' : panelMode === 'delete' ? '删除交易' : '交易详情' }}
        </DialogTitle>
        <button type="button" aria-label="关闭详情" :disabled="locked" @click="close"><X :size="20" /></button>
      </header>
      <DialogDescription class="sr-only">查看、编辑、退款或删除当前交易</DialogDescription>

      <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
      <p v-if="loading" class="muted">正在读取交易详情…</p>
      <aside v-else-if="loadError" class="alert-box" role="alert">
        无法读取交易详情。
        <button v-if="txId" type="button" @click="loadDetail(txId)">重试</button>
      </aside>

      <template v-else-if="detail">
        <!-- VIEW MODE -->
        <template v-if="panelMode === 'view'">
          <div class="summary-block">
            <div class="meta-bar">
              <span class="v5-chip" :class="detail.tx_kind === 'income' || detail.tx_kind === 'refund' ? 'income' : detail.tx_kind === 'transfer' ? 'transfer' : 'expense'">
                {{ TX_KIND_LABELS[detail.tx_kind] || detail.tx_kind }}
              </span>
              <span class="v5-chip">{{ detail.flag === '!' ? '待核对 (!)' : '已核对 (*)' }}</span>
              <span v-if="detail.is_complex" class="v5-chip warn"><ShieldAlert :size="12" />复杂分录只读</span>
            </div>
            <div class="primary-amt" :class="detail.tx_kind === 'income' || detail.tx_kind === 'refund' ? 'c-income' : detail.tx_kind === 'transfer' ? 'c-transfer' : 'c-expense'">
              <MoneyText :value="txPrimaryAmount(detail).amount" :currency="txPrimaryAmount(detail).currency" />
            </div>
            <h3 class="tx-title">{{ detail.payee || detail.narration || '无备注交易' }}</h3>
            <p v-if="detail.payee && detail.narration" class="muted">{{ detail.narration }}</p>
            <p class="muted">{{ detail.tx_date }}</p>
          </div>

          <aside v-if="detail.is_complex" class="warn-box" role="note">
            该交易包含持仓成本或系统平账指令，为保护手工高级分录，仅支持只读查看，禁止页面编辑覆写。
          </aside>

          <section class="postings-card" aria-label="分录明细">
            <h4>分录明细</h4>
            <ul>
              <li v-for="(p, i) in detail.postings" :key="i">
                <span class="acc-info">
                  <strong>{{ p.account_alias }}</strong>
                  <small>{{ p.account }}</small>
                  <small v-if="p.total_price">@@ {{ p.total_price }} {{ p.price_currency }}</small>
                  <small v-if="p.cost">{ {{ p.cost }} {{ p.cost_currency }} }</small>
                </span>
                <MoneyText :value="p.amount" :currency="p.currency" />
              </li>
            </ul>
          </section>

          <div v-if="detail.tags.length || detail.links.length" class="tag-row">
            <span v-for="t in detail.tags" :key="t" class="badge">#{{ t }}</span>
            <span v-for="l in detail.links" :key="l" class="badge">^{{ l }}</span>
          </div>

          <!-- Bidirectional refund info -->
          <section v-if="detail.refund_summary || detail.refunds.length" class="refund-card" aria-label="退款汇总">
            <h4>退款冲销明细</h4>
            <div v-if="detail.refund_summary" class="refund-stats">
              <div><small>原支出</small><MoneyText :value="detail.refund_summary.original_amount" :currency="detail.refund_summary.currency" /></div>
              <div><small>累计已退</small><MoneyText :value="detail.refund_summary.refunded_amount" :currency="detail.refund_summary.currency" /></div>
              <div><small>实付净额</small><MoneyText :value="detail.refund_summary.net_amount" :currency="detail.refund_summary.currency" /></div>
            </div>
            <ul class="linked-list">
              <li v-for="r in detail.refunds" :key="r.id">
                <button type="button" @click="emit('select', r.id)">
                  <span>{{ r.tx_date }} · {{ r.narration || '退款' }}</span>
                  <MoneyText :value="txPrimaryAmount(r).amount" :currency="txPrimaryAmount(r).currency" />
                </button>
              </li>
            </ul>
          </section>

          <section v-if="detail.original_transaction" class="refund-card" aria-label="关联原交易">
            <h4>对应原支出交易</h4>
            <button type="button" class="orig-link" @click="emit('select', detail.original_transaction.id)">
              <span>{{ detail.original_transaction.tx_date }} · {{ detail.original_transaction.payee || detail.original_transaction.narration }}</span>
              <MoneyText
                :value="txPrimaryAmount(detail.original_transaction).amount"
                :currency="txPrimaryAmount(detail.original_transaction).currency"
              />
            </button>
          </section>

          <div class="action-grid">
            <button type="button" :disabled="detail.is_complex" @click="openEdit"><Pencil :size="16" />编辑</button>
            <button v-if="canRefund" type="button" @click="openRefund"><RotateCcw :size="16" />记录退款</button>
            <button type="button" @click="emit('duplicate', txToPresetTemplate(detail))"><Copy :size="16" />复制再记</button>
            <button type="button" @click="showSaveTpl = !showSaveTpl"><BookmarkPlus :size="16" />存为模板</button>
            <button type="button" @click="toggleSourcePreview"><Code2 :size="16" />查看源码</button>
            <button type="button" class="danger-btn" :disabled="detail.id.startsWith('pad:')" @click="panelMode = 'delete'"><Trash2 :size="16" />删除</button>
          </div>

          <section v-if="showSource" class="inline-box" aria-label="Beancount 源码预览">
            <template v-if="prefs.hidden && !revealSourcePrivate">
              <p class="muted">隐私模式已隐藏源码预览。</p>
              <button type="button" @click="revealSourcePrivate = true"><Eye :size="15" />临时查看源码</button>
            </template>
            <p v-else-if="sourceError" class="warn-box" role="alert">{{ sourceError }}</p>
            <template v-else-if="sourceSlice">
              <small class="muted mono">{{ sourceSlice.source_file }} : L{{ sourceSlice.source_lineno }}-L{{ sourceSlice.source_endline }}</small>
              <pre class="code-block">{{ sourceSlice.content }}</pre>
            </template>
            <p v-else class="muted">正在校验文件哈希并读取源码…</p>
          </section>

          <div v-if="showSaveTpl" class="inline-box">
            <label class="field">
              <span>模板名称</span>
              <input v-model="tplName" type="text" maxlength="40" placeholder="输入快捷模板名称" aria-label="新模板名称" />
            </label>
            <button type="button" class="primary" :disabled="savingTpl || !tplName.trim()" @click="saveAsTemplate">确认存为模板</button>
          </div>
        </template>

        <!-- EDIT MODE -->
        <form v-else-if="panelMode === 'edit'" class="edit-form" @submit.prevent="submitEdit">
          <fieldset :disabled="locked || isConflict">
            <div class="row-2">
              <label class="field">
                <span>日期</span>
                <input v-model="editDay" type="date" aria-label="编辑日期" required />
              </label>
              <div class="field">
                <span>核对状态</span>
                <AppleSelect
                  v-model="editFlag"
                  aria-label="编辑核对状态"
                  :options="flagOptions"
                  :searchable="false"
                  :disabled="locked || isConflict"
                />
              </div>
            </div>
            <label class="field">
              <span>交易方</span>
              <input v-model="editPayee" type="text" maxlength="200" aria-label="编辑交易方" />
            </label>
            <label class="field">
              <span>备注</span>
              <input v-model="editNarration" type="text" maxlength="500" aria-label="编辑备注" />
            </label>
            <div class="edit-postings">
              <h4>分录（借正贷负须平衡）</h4>
              <div v-for="(p, i) in editPostings" :key="i" class="ep-row">
                <AppleSelect
                  v-model="p.account"
                  :aria-label="`编辑分录账户 ${i + 1}`"
                  placeholder="选择账户"
                  :options="postingAccountOptions(p.account)"
                  :disabled="locked || isConflict"
                />
                <input v-model="p.amount" type="text" inputmode="decimal" :aria-label="`编辑分录金额 ${i + 1}`" required />
                <span class="curr">
                  <button v-if="detail.tx_kind === 'expense' || detail.tx_kind === 'income'"
                    type="button" :aria-label="`切换分录正负号 ${i + 1}`"
                    @click="p.amount = p.amount.startsWith('-') ? p.amount.slice(1) : '-' + p.amount">±</button>
                  {{ p.currency }}
                </span>
              </div>
            </div>
          </fieldset>

          <aside v-if="phase === 'failed'" class="alert-box" role="alert">
            <span v-if="isConflict">该交易已在其他页面修改，请刷新最新内容后再编辑。</span>
            <span v-else-if="isComplexErr">复杂分录禁止编辑覆写。</span>
            <span v-else>保存失败，请检查借贷是否平衡、日期与账户状态。</span>
            <button v-if="isConflict && txId" type="button" @click="loadDetail(txId)">刷新最新内容</button>
          </aside>
          <aside v-if="phase === 'unconfirmed'" class="alert-box" role="alert">
            <span>提交结果未确认，请勿重复提交。</span>
            <button type="button" :disabled="checking" @click="check">核对提交结果</button>
          </aside>

          <footer class="drawer-foot">
            <button type="button" :disabled="locked" @click="panelMode = 'view'; reset()">返回</button>
            <button type="submit" class="primary" :disabled="locked || isConflict">{{ phase === 'saving' ? '保存中…' : '保存修改' }}</button>
          </footer>
        </form>

        <!-- REFUND MODE -->
        <form v-else-if="panelMode === 'refund'" class="edit-form" @submit.prevent="submitRefund">
          <div class="refund-stats">
            <div><small>原支出</small><MoneyText :value="refundOriginalTotal" :currency="refundCurrency" /></div>
            <div><small>已退</small><MoneyText :value="refundAlready" :currency="refundCurrency" /></div>
            <div><small>剩余可退</small><MoneyText :value="refundRemaining" :currency="refundCurrency" /></div>
          </div>
          <p class="muted">退款严格冲减原支出分类，不计入收入。</p>
          <fieldset :disabled="locked">
            <div class="row-2">
              <label class="field">
                <span>退款日期</span>
                <input v-model="refundDay" type="date" aria-label="退款日期" required />
              </label>
              <label class="field">
                <span>退款金额 ({{ refundCurrency }})</span>
                <input v-model="refundAmount" type="text" inputmode="decimal" aria-label="退款金额" required />
              </label>
            </div>
            <div v-if="expensePostings.length > 1" class="field">
              <span>冲减支出科目</span>
              <AppleSelect
                v-model="refundExpenseAccount"
                aria-label="冲减支出科目"
                placeholder="选择支出科目"
                :options="refundExpenseOptions"
                :disabled="locked"
              />
            </div>
            <div class="field">
              <span>收款账户（默认原路退回，可改选）</span>
              <AppleSelect
                v-model="refundReceivedAccount"
                aria-label="退款收款账户"
                placeholder="选择收款账户"
                :options="refundReceivedOptions"
                :disabled="locked"
              />
            </div>
            <label class="field">
              <span>退款备注</span>
              <input v-model="refundNarration" type="text" maxlength="500" aria-label="退款备注" />
            </label>
            <div v-if="isOverLimit" class="warn-box" role="alert">
              <p>累计退款金额将超过原支出金额，请确认并非重复退录。</p>
              <label class="check-line"><input v-model="confirmOverLimit" type="checkbox" />我确认本次退款超过原支出金额</label>
            </div>
          </fieldset>

          <aside v-if="phase === 'failed'" class="alert-box" role="alert">
            <span>退款失败（{{ errorCode || '校验未通过' }}），请检查金额与收款账户。</span>
          </aside>
          <aside v-if="phase === 'unconfirmed'" class="alert-box" role="alert">
            <span>提交结果未确认，请勿重复提交。</span>
            <button type="button" :disabled="checking" @click="check">核对提交结果</button>
          </aside>

          <footer class="drawer-foot">
            <button type="button" :disabled="locked" @click="panelMode = 'view'; reset()">返回</button>
            <button
              type="submit"
              class="primary"
              :disabled="locked || !isPositive(refundAmount) || !refundReceivedAccount || (isOverLimit && !confirmOverLimit)"
            >
              {{ phase === 'saving' ? '提交中…' : '确认记录退款' }}
            </button>
          </footer>
        </form>

        <!-- DELETE CONFIRM -->
        <div v-else-if="panelMode === 'delete'" class="edit-form">
          <p class="warn-box">确认永久删除该笔交易（{{ detail.tx_date }} · {{ detail.payee || detail.narration || '无备注' }}）？删除后会重新校验账本并刷新投影。</p>
          <aside v-if="phase === 'failed'" class="alert-box" role="alert">
            <span v-if="isConflict">该交易已在其他页面修改，请刷新后再试。</span>
            <span v-else>删除失败，可能影响历史余额断言。</span>
            <button v-if="isConflict && txId" type="button" @click="loadDetail(txId)">刷新最新内容</button>
          </aside>
          <aside v-if="phase === 'unconfirmed'" class="alert-box" role="alert">
            <span>提交结果未确认，请勿重复提交。</span>
            <button type="button" :disabled="checking" @click="check">核对提交结果</button>
          </aside>
          <footer class="drawer-foot">
            <button type="button" :disabled="locked" @click="panelMode = 'view'; reset()">取消</button>
            <button type="button" class="danger-solid" :disabled="locked || isConflict" @click="confirmDelete">
              {{ phase === 'saving' ? '删除中…' : '确认删除' }}
            </button>
          </footer>
        </div>
      </template>
    </DialogContent>
  </DialogRoot>
</template>

<style scoped>
.sr-only { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }
.v5-shade, .v5-detail-drawer { position:fixed; inset:0; z-index:30; }
.v5-shade { background: rgba(29, 29, 31, .42); backdrop-filter: blur(4px); }
.v5-detail-drawer {
  left: auto; width: 492px; max-width: 100vw; background: var(--surface); color: var(--ink);
  overflow-y: auto; padding: 18px 22px 26px; border-left: 1px solid var(--line);
  box-shadow: var(--shadow-lg); display: grid; gap: 14px; align-content: start;
}
.drawer-head {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding-bottom: 12px; border-bottom: 1px solid var(--line);
}
.drawer-foot {
  display: flex; align-items: center; justify-content: flex-end; gap: 8px;
  padding-top: 12px; border-top: 1px solid var(--line);
}
.meta-bar { display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; }
.drawer-head h2 { margin: 0; font-size: 16px; font-weight: 700; }
.badge { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: var(--radius-sm); background: var(--subtle); font-size: 11.5px; color: var(--muted); }
.warn-badge { color: var(--warn); background: var(--warn-soft); }
.summary-block { padding: 12px 8px 6px; text-align: center; }
.tx-title { margin: 6px 0 0; font-size: 15px; font-weight: 700; }
.muted { color: var(--muted); font-size: 12.5px; margin: 3px 0 0; }
.primary-amt :deep(.money) { font-size: 28px; margin-top: 4px; color: inherit; }
.warn-box { padding:12px; border-radius:12px; background:var(--warn-soft); color:var(--warn); font-size:13px; display:grid; gap:8px; }
.check-line { display:flex; align-items:center; gap:8px; font-weight:600; }
.postings-card, .refund-card, .inline-box { padding:12px 14px; border:1px solid var(--line); border-radius:12px; display:grid; gap:10px; }
.postings-card h4, .refund-card h4, .edit-postings h4 { margin:0; font-size:13px; color:var(--muted); font-weight:600; }
.postings-card li { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:6px 0; border-top:1px solid var(--line); }
.postings-card li:first-child { border-top:none; }
.acc-info { min-width:0; }
.acc-info strong { display:block; font-size:14px; }
.acc-info small { display:block; font-size:12px; color:var(--muted); margin-left:0; }
.postings-card :deep(.money) { font-size:14px; margin:0; white-space:nowrap; }
.tag-row { display:flex; flex-wrap:wrap; gap:6px; }
.refund-stats { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
.refund-stats small { display:block; font-size:12px; color:var(--muted); margin-left:0; }
.refund-stats :deep(.money) { font-size:14px; margin:2px 0 0; }
.linked-list button, .orig-link { width:100%; justify-content:space-between; background:var(--bg); border:1px solid var(--line); color:var(--ink); font-weight:500; font-size:13px; padding:8px 10px; }
.linked-list :deep(.money), .orig-link :deep(.money) { font-size:13px; margin:0; }
.action-grid { display:flex; flex-wrap:wrap; gap:8px; }
.action-grid button { border:1px solid var(--line); background:var(--surface); color:var(--ink); font-size:13px; min-height:38px; padding:0 12px; }
.action-grid button.danger-btn { color:var(--expense); }
.danger-solid { background:var(--expense); color:var(--surface); padding:0 16px; }
.edit-form, fieldset { display:grid; gap:12px; min-width:0; }
.row-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.field { display:grid; gap:5px; font-size:13px; color:var(--muted); min-width:0; }
.field input { min-height:40px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 10px; border-radius:9px; font-size:14px; width:100%; min-width:0; max-width:100%; box-sizing:border-box; }
.edit-postings { display:grid; gap:8px; padding:10px; background:var(--bg); border-radius:10px; border:1px solid var(--line); min-width:0; }
.ep-row { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(0,1fr) auto; gap:6px; align-items:center; min-width:0; }
.ep-row input { min-height:40px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:4px 8px; border-radius:8px; font-size:13px; min-width:0; max-width:100%; box-sizing:border-box; }
.curr { font-size:12px; color:var(--muted); font-weight:600; }
.alert-box { padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:12px; font-size:13px; color:var(--muted); display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.source-pre { margin:0; padding:10px; border-radius:8px; background:var(--bg); border:1px solid var(--line); font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace; overflow-x:auto; white-space:pre-wrap; word-break:break-all; }
@media(max-width:767px) {
  .v5-detail-drawer { top:auto; width:100%; max-height:94dvh; border-left:none; border-radius:24px 24px 0 0; padding:16px 16px max(20px,env(safe-area-inset-bottom)); }
  .v5-detail-drawer::before { content: ''; width: 42px; height: 5px; border-radius: 999px; background: var(--line-strong); margin: -4px auto 2px; }
  .drawer-head { padding-bottom: 12px; }
  .field input, .ep-row input { font-size:16px; min-height:44px; }
  .ep-row { grid-template-columns:minmax(0,1fr) auto; gap:8px; padding:10px; border:1px solid var(--line); border-radius:12px; background:var(--surface); }
  .ep-row > :first-child { grid-column:1 / -1; }
  .ep-row input { width:100%; }
}
</style>
