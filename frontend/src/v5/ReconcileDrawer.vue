<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, ChevronRight, Eye, Scale, X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { isValidAmount, isZero } from '../utils/decimal'
import { accountSelectOptions, type Account } from './accounts'
import AppleSelect from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import { usePreferences } from './preferences'
import { useOperation } from './useOperation'

const props = defineProps<{
  account: Account | null
  allAccounts: Account[]
  defaultCurrency: string
}>()
const emit = defineEmits<{
  close: []
  done: []
  inspectTransactions: [accountName: string]
  lock: [locked: boolean]
}>()

const prefs = usePreferences()
const { phase, errorCode, reset, submit, check, checking } = useOperation()

const tomorrowIso = () => {
  const d = new Date()
  d.setDate(d.getDate() + 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

const revealPrivate = ref(false)
const assertDate = ref(tomorrowIso())
const currency = ref('CNY')
const actualBalance = ref('')
const preview = ref<{
  book_balance: string
  actual_balance: string | null
  diff: string | null
  last_assertion: { assert_date: string; amount_dec: string; currency: string; has_pad: number } | null
  recent_tx_count: number
} | null>(null)
const adjustmentAccount = ref('')
const narration = ref('余额对账调整')
const showPad = ref(false)
const confirmPad = ref(false)

const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
watch(locked, val => emit('lock', val), { flush: 'sync' })

const adjustCandidates = computed(() =>
  props.allAccounts.filter(a => a.active && (a.name.startsWith('Expenses:') || a.name.startsWith('Equity:'))),
)
const padCandidates = computed(() =>
  props.allAccounts.filter(a => a.active && a.name.startsWith('Equity:')),
)
const adjustOptions = computed(() => accountSelectOptions(adjustCandidates.value))
const padOptions = computed(() => accountSelectOptions(padCandidates.value))
const chosenAffectsBudget = computed(() => adjustmentAccount.value.startsWith('Expenses:'))
const hasDiff = computed(() => preview.value?.diff !== null && preview.value?.diff !== undefined && !isZero(preview.value.diff))
const canAssertOnly = computed(() =>
  !locked.value && !!preview.value && preview.value.diff !== null && isZero(preview.value.diff),
)

async function refreshPreview() {
  if (!props.account || !assertDate.value || !currency.value) return
  const params = new URLSearchParams({ assert_date: assertDate.value, currency: currency.value })
  if (actualBalance.value.trim() && isValidAmount(actualBalance.value.trim())) {
    params.set('actual_balance', actualBalance.value.trim())
  }
  const res = await fetch(
    `/api/v1/accounts/${encodeURIComponent(props.account.name)}/reconcile-preview?${params.toString()}`,
    { cache: 'no-store' },
  )
  if (res.ok) preview.value = await res.json()
}

watch(() => props.account, acc => {
  if (!acc) return
  reset()
  revealPrivate.value = false
  assertDate.value = tomorrowIso()
  const codes = Object.keys(acc.balances)
  currency.value = acc.currencies[0] || codes[0] || props.defaultCurrency
  actualBalance.value = acc.balances[currency.value] ?? '0'
  adjustmentAccount.value = adjustCandidates.value[0]?.name ?? ''
  narration.value = '余额对账调整'
  showPad.value = false
  confirmPad.value = false
  refreshPreview()
})

watch([assertDate, currency, actualBalance], () => {
  if (props.account) refreshPreview()
})

watch(phase, state => {
  if (state === 'completed') {
    reset()
    emit('done')
    emit('close')
  }
})

function submitReconcile(strategy: 'assert_only' | 'explicit_adjustment' | 'pad_advanced') {
  if (!props.account || locked.value || !isValidAmount(actualBalance.value.trim())) return
  submit(`/api/v1/accounts/${encodeURIComponent(props.account.name)}/reconcile`, {
    assert_date: assertDate.value,
    currency: currency.value,
    actual_balance: actualBalance.value.trim(),
    strategy,
    ...(strategy !== 'assert_only' ? { adjustment_account: adjustmentAccount.value, narration: narration.value.trim() } : {}),
    ...(strategy === 'pad_advanced' ? { confirm_pad: confirmPad.value } : {}),
  })
}

function close() {
  if (locked.value) return
  emit('close')
}

function togglePad() {
  showPad.value = !showPad.value
  if (showPad.value && !padCandidates.value.some(a => a.name === adjustmentAccount.value)) {
    adjustmentAccount.value = padCandidates.value[0]?.name ?? ''
  }
}
</script>

<template>
  <DialogRoot :open="!!account" @update:open="val => { if (!val) close() }">
    <DialogOverlay class="v5-shade" />
    <DialogContent v-if="account" class="v5-rec-drawer">
      <header class="drawer-head">
        <DialogTitle><Scale :size="19" />余额对账 · {{ account.alias }}</DialogTitle>
        <button type="button" aria-label="关闭对账" :disabled="locked" @click="close"><X :size="20" /></button>
      </header>
      <DialogDescription class="desc">{{ account.name }} · 默认一致写断言，有差额优先查流水或记录显式调整</DialogDescription>

      <aside v-if="prefs.hidden && !revealPrivate" class="privacy-gate">
        <p>隐私模式已隐藏余额对账详情。</p>
        <button type="button" @click="revealPrivate = true"><Eye :size="15" />临时查看并对账</button>
      </aside>

      <div v-else class="body">
        <fieldset :disabled="locked" class="fields">
          <div class="row-2">
            <label class="field">
              <span>断言日期（含前一日交易）</span>
              <input v-model="assertDate" type="date" aria-label="对账日期" required />
            </label>
            <label class="field">
              <span>币种</span>
              <input v-model="currency" type="text" maxlength="12" aria-label="对账币种" required />
            </label>
          </div>
          <label class="field">
            <span>实际余额（银行/钱包实有金额）</span>
            <input v-model="actualBalance" type="text" inputmode="decimal" aria-label="实际余额" required />
          </label>
        </fieldset>

        <section v-if="preview" class="summary-card">
          <div class="stat-grid">
            <div><small>账面余额</small><MoneyText :value="preview.book_balance" :currency="currency" /></div>
            <div><small>实际余额</small><MoneyText :value="preview.actual_balance" :currency="currency" /></div>
            <div><small>差额 (实际−账面)</small><MoneyText :value="preview.diff" :currency="currency" /></div>
          </div>
          <small v-if="preview.last_assertion" class="muted">
            上次已对账：{{ preview.last_assertion.assert_date }} · 期间流水 {{ preview.recent_tx_count }} 笔
          </small>
        </section>

        <template v-if="canAssertOnly">
          <p class="ok-box">账实一致（差额为 0），可直接写入标准 Beancount balance 断言。</p>
          <button type="button" class="primary" :disabled="locked" @click="submitReconcile('assert_only')">
            {{ phase === 'saving' ? '提交中…' : '写入余额断言 (balance)' }}
          </button>
        </template>

        <template v-else-if="hasDiff">
          <section class="diff-actions">
            <h3>存在差额，按推荐顺序处理：</h3>
            <button type="button" class="secondary-btn" @click="emit('inspectTransactions', account.name)">
              1. 查看该账户流水补漏 / 纠错（推荐）
            </button>

            <div class="adjust-box">
              <strong>2. 确认无法查明：记录显式固定金额调整 + 断言</strong>
              <div class="field">
                <span>调整对手科目</span>
                <AppleSelect v-model="adjustmentAccount" aria-label="调整对手科目" placeholder="选择对手科目" :options="adjustOptions" :disabled="locked" />
              </div>
              <p class="muted">
                {{ chosenAffectsBudget ? '提示：所选为支出科目，该调整额将计入当月消费与预算。' : '提示：所选为权益科目，不计入当月消费与预算。' }}
              </p>
              <label class="field">
                <span>调整说明</span>
                <input v-model="narration" type="text" maxlength="200" aria-label="调整说明" />
              </label>
              <button
                type="button"
                class="primary"
                :disabled="locked || !adjustmentAccount"
                @click="submitReconcile('explicit_adjustment')"
              >
                {{ phase === 'saving' ? '提交中…' : '记录显式调整并写断言' }}
              </button>
            </div>

            <div class="pad-section">
              <button type="button" class="more-toggle" :aria-expanded="showPad" @click="togglePad">
                <component :is="showPad ? ChevronDown : ChevronRight" :size="15" />
                3. 高级选项：pad 动态平账（仅建议期初或进阶用户）
              </button>
              <div v-if="showPad" class="pad-box">
                <p class="warn-text">注意：pad 会随历史交易变动动态重算金额，补录旧交易可能触发 Unused Pad 校验错误并引发全量校验。</p>
                <div class="field">
                  <span>Pad 对手权益科目</span>
                  <AppleSelect v-model="adjustmentAccount" aria-label="Pad 对手科目" placeholder="选择权益科目" :options="padOptions" :disabled="locked" />
                </div>
                <label class="check-line"><input v-model="confirmPad" type="checkbox" />我了解 pad 动态联动风险并确认写入</label>
                <button
                  type="button"
                  :disabled="locked || !confirmPad || !adjustmentAccount"
                  @click="submitReconcile('pad_advanced')"
                >写入 pad + balance</button>
              </div>
            </div>
          </section>
        </template>

        <aside v-if="phase === 'failed'" class="alert-box" role="alert">
          对账写入失败（{{ errorCode || '校验未通过' }}），请检查日期、币种精度或已有历史断言。
        </aside>
        <aside v-if="phase === 'unconfirmed'" class="alert-box" role="alert">
          <span>提交结果未确认，请勿重复提交。</span>
          <button type="button" :disabled="checking" @click="check">核对提交结果</button>
        </aside>
      </div>
    </DialogContent>
  </DialogRoot>
</template>

<style scoped>
.v5-shade, .v5-rec-drawer { position:fixed; inset:0; z-index:30; }
.v5-shade { background:rgb(8 16 24 / 38%); }
.v5-rec-drawer {
  left:auto; width:460px; max-width:100vw; background:var(--surface); color:var(--ink);
  overflow-y:auto; padding:18px 22px 24px; border-left:1px solid var(--line); display:grid; gap:14px; align-content:start;
}
.drawer-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.drawer-head h2 { margin:0; font-size:19px; display:flex; align-items:center; gap:6px; }
.desc, .muted { font-size:13px; color:var(--muted); margin:0; }
.privacy-gate { padding:16px; border-radius:12px; background:var(--bg); border:1px solid var(--line); display:grid; gap:10px; justify-items:start; }
.body, .fields, .diff-actions, .adjust-box, .pad-box { display:grid; gap:12px; min-width:0; }
.row-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.field { display:grid; gap:5px; font-size:13px; color:var(--muted); }
.field input { min-height:40px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 10px; border-radius:9px; font-size:14px; width:100%; min-width:0; max-width:100%; box-sizing:border-box; }
.summary-card, .adjust-box, .pad-box { padding:12px; border-radius:12px; background:var(--bg); border:1px solid var(--line); }
.stat-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
.stat-grid small { display:block; font-size:12px; color:var(--muted); margin-left:0; }
.stat-grid :deep(.money) { font-size:15px; margin:2px 0 0; }
.ok-box { padding:10px 12px; border-radius:10px; background:var(--soft); color:var(--accent); font-size:13px; margin:0; }
.diff-actions h3 { margin:0; font-size:14px; }
.secondary-btn { border:1px solid var(--line); background:var(--surface); color:var(--ink); justify-content:flex-start; }
.more-toggle { justify-content:flex-start; font-size:13px; color:var(--muted); padding:4px 0; min-height:34px; }
.warn-text { font-size:12px; color:var(--warn); background:var(--warn-soft); padding:8px 10px; border-radius:8px; margin:0; }
.check-line { display:flex; align-items:center; gap:6px; font-size:13px; }
.alert-box { padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:12px; font-size:13px; color:var(--muted); display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
@media(max-width:767px) {
  .v5-rec-drawer { top:auto; width:100%; max-height:92dvh; border-left:none; border-radius:24px 24px 0 0; padding:14px 16px max(18px,env(safe-area-inset-bottom)); }
  .v5-rec-drawer::before { content:''; width:42px; height:5px; border-radius:999px; background:var(--line-strong); margin:0 auto 4px; }
  .field input { font-size:16px; min-height:44px; }
  .stat-grid { gap:6px; }
  .stat-grid :deep(.money) { font-size:13px; white-space:nowrap; }
}
</style>
