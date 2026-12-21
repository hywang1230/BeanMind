<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Pin, Plus, Trash2, X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { isPositive } from '../utils/decimal'
import { accountSelectOptions, type AccountList } from './accounts'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import { activeByRoot, type TemplateRecord, type TxMode } from './transactions'

const props = defineProps<{
  open: boolean
  templates: TemplateRecord[]
}>()
const emit = defineEmits<{
  'update:open': [value: boolean]
  changed: []
}>()

const accountList = ref<AccountList | null>(null)
const editingId = ref<string | null>(null)
const name = ref('')
const icon = ref('')
const txKind = ref<TxMode>('expense')
const category = ref('')
const account = ref('')
const toAccount = ref('')
const amount = ref('')
const currency = ref('CNY')
const payee = ref('')
const narration = ref('')
const isPinned = ref(true)
const saving = ref(false)
const error = ref('')

const accounts = computed(() => accountList.value?.accounts ?? [])
const expenseAccounts = computed(() => activeByRoot(accounts.value, ['Expenses']))
const incomeAccounts = computed(() => activeByRoot(accounts.value, ['Income']))
const fundingAccounts = computed(() => activeByRoot(accounts.value, ['Assets', 'Liabilities']))
const categoryAccounts = computed(() => (txKind.value === 'income' ? incomeAccounts.value : expenseAccounts.value))
const txKindOptions: SelectOption[] = [
  { value: 'expense', label: '支出' },
  { value: 'income', label: '收入' },
  { value: 'transfer', label: '转账' },
]
const categoryOptions = computed(() => accountSelectOptions(categoryAccounts.value))
const fundingOptions = computed(() => accountSelectOptions(fundingAccounts.value))

watch(txKind, kind => {
  if (kind === 'transfer') {
    if (toAccount.value && !fundingAccounts.value.some(a => a.name === toAccount.value)) toAccount.value = ''
    return
  }
  if (category.value && !categoryAccounts.value.some(a => a.name === category.value)) category.value = ''
})

async function loadAccounts() {
  try {
    const res = await fetch('/api/v1/accounts', { cache: 'no-store' })
    if (res.ok) {
      accountList.value = await res.json()
      currency.value = accountList.value?.currency ?? 'CNY'
    }
  } catch { /* ignore */ }
}

function resetEditor() {
  editingId.value = null
  name.value = ''
  icon.value = ''
  txKind.value = 'expense'
  category.value = ''
  account.value = ''
  toAccount.value = ''
  amount.value = ''
  currency.value = accountList.value?.currency ?? 'CNY'
  payee.value = ''
  narration.value = ''
  isPinned.value = true
  error.value = ''
}

function startEdit(tpl: TemplateRecord) {
  editingId.value = tpl.id
  name.value = tpl.name
  icon.value = tpl.icon ?? ''
  txKind.value = tpl.tx_kind
  category.value = tpl.payload.category ?? ''
  account.value = tpl.payload.account ?? ''
  toAccount.value = tpl.payload.to_account ?? ''
  amount.value = tpl.payload.amount ?? ''
  currency.value = tpl.payload.currency ?? accountList.value?.currency ?? 'CNY'
  payee.value = tpl.payload.payee ?? ''
  narration.value = tpl.payload.narration ?? ''
  isPinned.value = tpl.is_pinned
  error.value = ''
}

watch(() => props.open, isOpen => {
  if (isOpen) {
    resetEditor()
    loadAccounts()
  }
})

async function submitTemplate() {
  if (saving.value || !name.value.trim()) return
  if (amount.value.trim() && !isPositive(amount.value.trim())) {
    error.value = '固定金额须为正数，或留空表示每次手输'
    return
  }
  saving.value = true
  error.value = ''
  try {
    const payload: Record<string, unknown> = {
      ...(account.value ? { account: account.value } : {}),
      ...(txKind.value === 'transfer'
        ? (toAccount.value ? { to_account: toAccount.value } : {})
        : (category.value ? { category: category.value } : {})),
      ...(amount.value.trim() ? { amount: amount.value.trim() } : {}),
      ...(currency.value ? { currency: currency.value } : {}),
      ...(payee.value.trim() ? { payee: payee.value.trim() } : {}),
      ...(narration.value.trim() ? { narration: narration.value.trim() } : {}),
    }
    const url = editingId.value ? `/api/v1/templates/${editingId.value}` : '/api/v1/templates'
    const res = await fetch(url, {
      method: editingId.value ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: name.value.trim(),
        icon: icon.value.trim() || null,
        tx_kind: txKind.value,
        is_pinned: isPinned.value,
        payload,
      }),
    })
    if (!res.ok) throw new Error()
    resetEditor()
    emit('changed')
  } catch {
    error.value = '保存模板失败，请检查填写内容'
  } finally {
    saving.value = false
  }
}

async function removeTemplate(id: string) {
  const res = await fetch(`/api/v1/templates/${id}`, { method: 'DELETE' })
  if (res.ok) {
    if (editingId.value === id) resetEditor()
    emit('changed')
  }
}
</script>

<template>
  <DialogRoot :open="open" @update:open="val => emit('update:open', val)">
    <DialogOverlay class="v5-shade" />
    <DialogContent class="v5-tpl-drawer">
      <header class="drawer-head">
        <DialogTitle>管理快捷模板</DialogTitle>
        <button type="button" aria-label="关闭模板管理" @click="emit('update:open', false)"><X :size="20" /></button>
      </header>
      <DialogDescription class="desc">预设常用分类与账户，金额可固定也可留空。</DialogDescription>

      <ul v-if="templates.length" class="tpl-list">
        <li v-for="tpl in templates" :key="tpl.id">
          <button type="button" class="tpl-item" @click="startEdit(tpl)">
            <span>
              <strong>{{ tpl.icon ? tpl.icon + ' ' : '' }}{{ tpl.name }}</strong>
              <Pin v-if="tpl.is_pinned" :size="13" class="pin" />
              <small>{{ tpl.tx_kind === 'expense' ? '支出' : tpl.tx_kind === 'income' ? '收入' : '转账' }} · 已用 {{ tpl.use_count }} 次</small>
            </span>
            <MoneyText v-if="tpl.payload.amount" :value="tpl.payload.amount" :currency="tpl.payload.currency || 'CNY'" />
            <small v-else>留空金额</small>
          </button>
          <button type="button" class="del-btn" :aria-label="'删除模板' + tpl.name" @click="removeTemplate(tpl.id)">
            <Trash2 :size="16" />
          </button>
        </li>
      </ul>
      <p v-else class="empty">还没有快捷模板，在下方新建第一条。</p>

      <form class="editor" @submit.prevent="submitTemplate">
        <div class="editor-head">
          <h3>{{ editingId ? '编辑模板' : '新建模板' }}</h3>
          <button v-if="editingId" type="button" class="small-btn" @click="resetEditor"><Plus :size="14" />改建新模板</button>
        </div>
        <div class="pair">
          <label>模板名称<input v-model="name" required maxlength="40" placeholder="如：咖啡 / 地铁" /></label>
          <label>图标（选填）<input v-model="icon" maxlength="8" placeholder="☕" /></label>
        </div>
        <div class="pair">
          <div class="field">
            <span>类型</span>
            <AppleSelect v-model="txKind" aria-label="模板类型" :options="txKindOptions" :searchable="false" />
          </div>
          <label>固定金额（留空则手输）<input v-model="amount" inputmode="decimal" placeholder="留空表示每次输入" /></label>
        </div>
        <div class="pair">
          <div v-if="txKind !== 'transfer'" class="field">
            <span>分类</span>
            <AppleSelect v-model="category" aria-label="分类" placeholder="不预设" empty-label="不预设" :options="categoryOptions" />
          </div>
          <div v-else class="field">
            <span>转入账户</span>
            <AppleSelect v-model="toAccount" aria-label="转入账户" placeholder="不预设" empty-label="不预设" :options="fundingOptions" />
          </div>
          <div class="field">
            <span>{{ txKind === 'transfer' ? '转出账户' : '资金账户' }}</span>
            <AppleSelect v-model="account" aria-label="资金账户" placeholder="不预设" empty-label="不预设" :options="fundingOptions" />
          </div>
        </div>
        <div class="pair">
          <label>默认商户<input v-model="payee" maxlength="200" placeholder="选填" /></label>
          <label>默认备注<input v-model="narration" maxlength="200" placeholder="选填" /></label>
        </div>
        <label class="pin-check"><input v-model="isPinned" type="checkbox" />固定显示在首页快捷区</label>
        <p v-if="error" role="alert">{{ error }}</p>
        <button type="submit" class="primary" :disabled="saving || !name.trim()">
          {{ saving ? '保存中…' : editingId ? '更新模板' : '保存新模板' }}
        </button>
      </form>
    </DialogContent>
  </DialogRoot>
</template>

<style scoped>
.v5-shade, .v5-tpl-drawer { position:fixed; inset:0; z-index:30; }
.v5-shade { background:rgb(8 16 24 / 38%); }
.v5-tpl-drawer {
  left:auto; width:460px; max-width:100vw; background:var(--surface); color:var(--ink);
  overflow-y:auto; padding:18px 22px 24px; border-left:1px solid var(--line); display:grid; gap:14px; align-content:start;
}
.drawer-head, .editor-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.drawer-head h2 { margin:0; font-size:20px; }
.desc, .empty { font-size:13px; color:var(--muted); margin:0; }
.tpl-list { border:1px solid var(--line); border-radius:12px; overflow:hidden; }
.tpl-list li { display:flex; align-items:center; border-top:1px solid var(--line); }
.tpl-list li:first-child { border-top:none; }
.tpl-item { flex:1; justify-content:space-between; text-align:left; color:var(--ink); border-radius:0; padding:10px 12px; font-weight:400; }
.tpl-item small { display:block; font-size:12px; color:var(--muted); }
.tpl-item :deep(.money) { font-size:14px; margin:0; }
.pin { display:inline; margin-left:4px; color:var(--accent); }
.del-btn { min-width:40px; color:var(--muted); }
.editor { display:grid; gap:10px; padding:14px; background:var(--bg); border-radius:14px; border:1px solid var(--line); }
.editor h3 { margin:0; font-size:15px; font-weight:650; }
.small-btn { min-height:32px; font-size:13px; }
.pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.editor label:not(.pin-check), .editor .field { display:grid; gap:5px; font-size:13px; color:var(--muted); min-width:0; }
.editor input:not([type=checkbox]) { min-height:40px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 9px; border-radius:8px; font-size:14px; width:100%; min-width:0; max-width:100%; box-sizing:border-box; }
.pin-check { display:flex; align-items:center; gap:8px; font-size:13px; color:var(--ink); }
@media(max-width:767px) {
  .v5-tpl-drawer { top:auto; width:100%; max-height:90dvh; border-left:none; border-radius:24px 24px 0 0; padding:14px 16px max(18px,env(safe-area-inset-bottom)); }
  .v5-tpl-drawer::before { content:''; width:42px; height:5px; border-radius:999px; background:var(--line-strong); margin:0 auto 4px; }
  .pair { grid-template-columns:1fr; }
  .editor input:not([type=checkbox]) { font-size:16px; min-height:44px; }
}
</style>
