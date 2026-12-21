<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronDown, ChevronRight, CornerDownRight, Folder, Plus, Scale, X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import { addAmounts } from '../utils/decimal'
import { availableCredit, groups, kindLabels, treeRows, type Account, type AccountList, type Group, type Row } from './accounts'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import ReconcileDrawer from './ReconcileDrawer.vue'
import { usePreferences } from './preferences'
import { SHELL_KEY } from './shell'
import { useOperation } from './useOperation'

const props = defineProps<{ categories: boolean }>()
const emit = defineEmits<{ changed: []; lock: [locked: boolean] }>()
const router = useRouter()
const prefs = usePreferences()
const shell = inject(SHELL_KEY, null)
const reconciling = ref<Account | null>(null)
const { phase, errorCode, reset, submit, check, checking } = useOperation()
const endpoint = '/api/v1/accounts'
const today = new Date()
const day = ref(`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}-${String(today.getDate()).padStart(2,'0')}`)
const showAll = ref(false)
const collapsed = ref(new Set<string>())
const data = ref<AccountList>()
const failed = ref(false)
const notice = ref('')
const sections = computed(() => groups
  .filter(group => !props.categories || group.category)
  .map(group => ({ ...group, rows: treeRows(data.value?.accounts ?? [], group.root, showAll.value) })))

const balanceOverview = computed(() => {
  const list = data.value
  if (!list || props.categories) return null
  const ccy = list.currency
  let assets = '0'
  let liabilities = '0'
  let assetCount = 0
  let liabCount = 0
  for (const a of list.accounts) {
    if (!a.active) continue
    if (a.name.startsWith('Assets:')) {
      assetCount += 1
      if (a.balances[ccy]) assets = addAmounts(assets, a.balances[ccy]!)
    } else if (a.name.startsWith('Liabilities:')) {
      liabCount += 1
      if (a.balances[ccy]) liabilities = addAmounts(liabilities, a.balances[ccy]!)
    }
  }
  const net = addAmounts(assets, liabilities)
  return { ccy, assets, liabilities, net, assetCount, liabCount }
})

let request = 0
async function load() {
  const id = ++request
  data.value = undefined
  failed.value = false
  if (!day.value) return
  try {
    const result = await fetch(`${endpoint}?day=${encodeURIComponent(day.value)}`, { cache: 'no-store' })
    if (!result.ok) throw new Error()
    const list: AccountList = await result.json()
    if (id === request) data.value = list
  } catch {
    if (id === request) failed.value = true
  }
}
watch(day, () => { notice.value = ''; load() }, { immediate: true })
if (shell) watch(shell.ledgerTick, () => load())

type Action = 'create' | 'update' | 'close' | 'reopen'
const draft = ref<{
  group: Group; row?: Row; action: Action; name: string; alias: string; kind: string; order: number | ''
  date: string; currencies: string; limit: string; code: string; statement: number | ''; due: number | ''; confirmed: boolean
}>()
const editingCard = computed(() => draft.value?.kind === 'credit' || draft.value?.kind === 'credit_card')
const kindOptions = computed<SelectOption[]>(() => {
  const d = draft.value
  if (!d) return []
  const kinds = d.group.kinds.includes(d.kind) ? d.group.kinds : [d.kind, ...d.group.kinds]
  return kinds.map(kind => ({ value: kind, label: kindLabels[kind] || kind }))
})
const titles = { create: '新增', update: '编辑', close: '归档', reopen: '重开' }
const locked = computed(() => phase.value === 'saving' || phase.value === 'unconfirmed')
const conflict = computed(() => /CONFLICT|VERSION|HTTP_409/.test(errorCode.value))
watch(locked, value => emit('lock', value), { flush: 'sync' })
watch(phase, state => {
  if (state !== 'completed') return
  notice.value = '已保存更改'
  draft.value = undefined
  reset()
  load()
  emit('changed')
})

function open(group: Group, row?: Row, action: Action = 'create') {
  if (!data.value || locked.value) return
  reset()
  notice.value = ''
  const account = action === 'create' ? undefined : row?.account
  const name = row?.name ?? group.root
  draft.value = {
    group, row, action, name: action === 'create' ? `${name}.` : name,
    alias: account?.alias ?? '',
    kind: account?.kind || group.kinds[0]!, order: account?.sort_order ?? 100,
    date: day.value, currencies: account?.currencies.join(', ') ?? '',
    limit: account?.credit_limit ?? '', code: account?.credit_limit_currency ?? data.value.currency,
    statement: account?.statement_day ?? '', due: account?.due_day ?? '', confirmed: false,
  }
}
function cancel() {
  if (locked.value) return
  draft.value = undefined
  reset()
}
function save() {
  const d = draft.value
  if (!d || !data.value || locked.value || conflict.value) return
  const command = { version: data.value.version, action: d.action, name: d.name }
  if (d.action === 'reopen') {
    if (d.confirmed) submit(endpoint, { ...command, confirm_remove_close: true })
    return
  }
  if (d.action === 'close') {
    submit(endpoint, { ...command, day: d.date })
    return
  }
  if (!d.alias.trim() || d.order === '') return
  const credit = editingCard.value
  const wasCard = d.action === 'update' && ['credit', 'credit_card'].includes(d.row?.account?.kind ?? '')
  submit(endpoint, {
    ...command, alias: d.alias.trim(), kind: d.kind, sort_order: d.order,
    ...(d.action === 'create' && { day: d.date, currencies: d.currencies.toUpperCase().split(/[,，\s]+/).filter(Boolean) }),
    ...((credit || wasCard) && {
      credit_limit: credit && d.limit ? d.limit : null,
      credit_limit_currency: credit && d.limit ? d.code.toUpperCase() : null,
      statement_day: credit && d.statement ? d.statement : null,
      due_day: credit && d.due ? d.due : null,
    }),
  })
}
</script>

<template>
  <section class="accounts">
    <header class="toolbar">
      <p class="v5-subline">{{ categories ? '收支分类树 · 排序权重与启用状态' : '五大科目 · 原币种余额与对账校准' }}</p>
      <div class="filters">
        <label>记账日期<input type="date" v-model="day" required :disabled="!!draft" /></label>
        <label><input type="checkbox" v-model="showAll" :disabled="!!draft" />含归档及未启用</label>
      </div>
    </header>
    <p v-if="notice" class="eyebrow mb-3" role="status">{{ notice }}</p>
    <p v-if="!day" role="alert">请选择记账日期。</p>
    <div v-else-if="failed" class="panel" role="alert">
      暂时无法读取，请检查服务连接和账本投影。
      <button @click="load">重新加载</button>
    </div>
    <p v-else-if="!data" role="status">正在读取…</p>
    <template v-else>
      <div v-if="balanceOverview" class="v5-grid-3 mb-4">
        <article class="panel">
          <div class="kpi-label"><span>主币种资产 ({{ balanceOverview.ccy }})</span><span class="v5-chip">{{ balanceOverview.assetCount }} 个账户</span></div>
          <div class="kpi-val"><MoneyText :value="balanceOverview.assets" :currency="balanceOverview.ccy" /></div>
        </article>
        <article class="panel">
          <div class="kpi-label"><span>主币种负债 ({{ balanceOverview.ccy }})</span><span class="v5-chip expense">{{ balanceOverview.liabCount }} 个账户</span></div>
          <div class="kpi-val c-expense"><MoneyText :value="balanceOverview.liabilities" :currency="balanceOverview.ccy" /></div>
        </article>
        <article class="panel">
          <div class="kpi-label"><span>主币种净额 ({{ balanceOverview.ccy }})</span><span class="v5-chip transfer">原币汇总</span></div>
          <div class="kpi-val c-transfer"><MoneyText :value="balanceOverview.net" :currency="balanceOverview.ccy" /></div>
        </article>
      </div>

      <section v-for="group in sections" :key="group.root" class="panel group-panel" :data-root="group.root">
        <header>
          <h2>
            <button :aria-expanded="!collapsed.has(group.root)" @click="collapsed.has(group.root) ? collapsed.delete(group.root) : collapsed.add(group.root)">
              <component :is="collapsed.has(group.root) ? ChevronRight : ChevronDown" :size="17" />
              {{ group.label }} <small>{{ group.rows.filter(row => row.account).length }}</small>
            </button>
          </h2>
          <button :aria-label="'新增' + group.label + (group.category ? '' : '账户')" @click="open(group)">
            <Plus :size="17" />{{ group.category ? '新增分类' : '新增账户' }}
          </button>
        </header>
        <template v-if="!collapsed.has(group.root)">
          <p v-if="!group.rows.length" class="empty">{{ showAll ? '还没有记录' : '该日暂无可用项目' }}</p>
          <ul v-else>
            <li v-for="row in group.rows" :key="row.name" :data-name="row.name" :style="{ '--depth': Math.min(row.depth, 4) }">
              <button v-if="row.account" class="edit-row" :aria-label="'编辑' + row.label" @click="open(group, row, 'update')">
                <CornerDownRight v-if="row.depth" class="branch" :size="15" />
                <span class="identity">
                  <strong>{{ row.label }}</strong>
                  <span v-if="!row.account.active" class="badge">{{ day < row.account.open_date ? '未启用' : '已归档' }}</span>
                  <span v-if="!categories && row.account.last_reconciled_date" class="badge">已对账 {{ row.account.last_reconciled_date }}</span>
                  <span v-if="!categories && row.account.kind" class="kind">{{ kindLabels[row.account.kind] || row.account.kind }}</span>
                  <small>{{ row.name }}</small>
                  <small v-if="row.account.statement_day || row.account.due_day">
                    <span v-if="row.account.statement_day">账单日 {{ row.account.statement_day }} 日 </span>
                    <span v-if="row.account.due_day">还款日 {{ row.account.due_day }} 日</span>
                  </small>
                </span>
                <span v-if="categories" class="secondary">排序 {{ row.account.sort_order }}</span>
                <span v-else class="numbers">
                  <MoneyText v-for="(value, code) in row.account.balances" :key="code" :value="value" :currency="code" />
                  <span v-if="!Object.keys(row.account.balances).length" class="secondary">{{ prefs.hidden ? '••••••' : '无余额' }}</span>
                  <template v-if="row.account.credit_limit && row.account.credit_limit_currency">
                    <small>额度 <MoneyText :value="row.account.credit_limit" :currency="row.account.credit_limit_currency" /></small>
                    <small>可用 <MoneyText :value="availableCredit(row.account)" :currency="row.account.credit_limit_currency" /></small>
                  </template>
                </span>
                <ChevronRight class="arrow" :size="16" />
              </button>
              <div v-else class="folder"><Folder :size="16" />{{ row.label }}</div>
              <button
                v-if="!categories && row.account && row.account.active && (group.root === 'Assets' || group.root === 'Liabilities')"
                class="child"
                :aria-label="'对账' + row.label"
                @click="reconciling = row.account"
              >
                <Scale :size="15" /><span>对账</span>
              </button>
              <button class="child" :aria-label="'在' + row.label + '下新增' + (group.category ? '子分类' : '子账户')" @click="open(group, row)">
                <Plus :size="17" /><span>{{ group.category ? '子分类' : '子账户' }}</span>
              </button>
            </li>
          </ul>
        </template>
      </section>
    </template>

    <DialogRoot :open="!!draft" @update:open="value => { if (!value) cancel() }">
      <DialogOverlay class="shade" />
      <DialogContent v-if="draft" class="drawer">
        <header>
          <DialogTitle>{{ titles[draft.action] }}{{ draft.group.category ? '分类' : '账户' }}</DialogTitle>
          <button aria-label="取消" :disabled="locked" @click="cancel"><X :size="20" /></button>
        </header>
        <DialogDescription class="description">
          {{ draft.group.label }}{{ draft.row ? ' / ' + draft.row.label : '' }}
          <small v-if="draft.row">{{ draft.row.name }}</small>
        </DialogDescription>
        <form @submit.prevent="save">
          <fieldset :disabled="locked || conflict">
            <template v-if="draft.action === 'reopen'">
              <p>重开将移除 {{ draft.row?.account?.close_date }} 的归档记录，原停用期间也将允许记账。要保留这段停用历史，请改为新建并在名称后加后缀。</p>
              <label class="choice"><input v-model="draft.confirmed" type="checkbox" required />我确认移除历史归档日期</label>
            </template>
            <template v-else-if="draft.action === 'close'">
              <p>从归档日期起不再用于记账，保留之前的流水。</p>
              <label>归档日期<input type="date" v-model="draft.date" required /></label>
            </template>
            <template v-else>
              <label>中文别名<input v-model="draft.alias" required maxlength="60" placeholder="输入显示名称" /></label>
              <div class="pair">
                <div v-if="draft.group.kinds.length > 1" class="field">
                <span>账户类型</span>
                <AppleSelect
                  v-model="draft.kind"
                  aria-label="账户类型"
                  :options="kindOptions"
                  :searchable="false"
                  :disabled="locked || conflict"
                />
              </div>
                <label>排序权重<input type="number" v-model="draft.order" required step="1" /></label>
              </div>
              <small>同级按权重从小到大排列。</small>
              <template v-if="draft.action === 'create'">
                <label>启用日期<input type="date" v-model="draft.date" required /></label>
                <label v-if="!draft.group.category">限定币种<input v-model.trim="draft.currencies" placeholder="留空不限，多个用逗号分隔" /></label>
              </template>
              <p v-else class="secondary">{{ draft.row?.account?.open_date }} 启用 · {{ draft.currencies || '不限币种' }}
                <span v-if="draft.row?.account?.close_date"> · {{ draft.row.account.close_date }} 归档</span>
              </p>
              <template v-if="editingCard">
                <p v-if="prefs.hidden" class="secondary">隐私模式已隐藏信用额度，关闭隐私模式后可编辑。</p>
                <div v-else class="pair">
                  <label>信用额度<input v-model.trim="draft.limit" inputmode="decimal" pattern="[0-9]+([.][0-9]+)?" placeholder="选填" /></label>
                  <label>额度币种<input v-model.trim="draft.code" :required="!!draft.limit" /></label>
                </div>
                <div class="pair">
                  <label>账单日<input type="number" min="1" max="31" v-model="draft.statement" placeholder="1–31" /></label>
                  <label>还款日<input type="number" min="1" max="31" v-model="draft.due" placeholder="1–31" /></label>
                </div>
              </template>
            </template>
          </fieldset>
          <aside v-if="phase === 'failed'" role="alert">
            <p v-if="conflict">账本已在其他页面修改，请刷新后重新编辑。</p>
            <p v-else-if="draft.action === 'close'">未能归档。请检查归档日期是否早于启用日期，或当天及以后是否仍有流水。</p>
            <p v-else>未保存，请检查名称、币种、金额精度和日期。</p>
            <button type="button" @click="cancel(); load()">刷新最新内容</button>
          </aside>
          <aside v-if="phase === 'unconfirmed'" role="alert">
            提交结果未确认，请勿重复提交。
            <button type="button" :disabled="checking" @click="check">核对提交结果</button>
          </aside>
          <footer>
            <button v-if="draft.action === 'update'" type="button" :disabled="locked || conflict" @click="open(draft.group, draft.row, draft.row?.account?.close_date ? 'reopen' : 'close')">
              {{ draft.row?.account?.close_date ? '重开' : '归档' }}
            </button>
            <button type="submit" class="primary" :disabled="locked || conflict || (draft.action === 'reopen' ? !draft.confirmed : draft.action !== 'close' && !draft.alias.trim())">
              {{ phase === 'saving' ? '保存中…' : draft.action === 'close' ? '确认归档' : draft.action === 'reopen' ? '确认重开' : '保存' }}
            </button>
          </footer>
        </form>
      </DialogContent>
    </DialogRoot>

    <ReconcileDrawer
      :account="reconciling"
      :all-accounts="data?.accounts ?? []"
      :default-currency="data?.currency ?? 'CNY'"
      @close="reconciling = null"
      @done="notice = '已完成余额对账'; load(); if (shell) shell.ledgerTick.value += 1"
      @inspect-transactions="() => { reconciling = null; router?.push('/transactions') }"
      @lock="emit('lock', $event)"
    />
  </section>
</template>

<style scoped>
.accounts { overflow-wrap: anywhere; }
.toolbar, .filters, .filters label, .folder, footer { display: flex; align-items: center; gap: 8px; }
.toolbar, footer { justify-content: space-between; }
.toolbar, .filters { flex-wrap: wrap; gap: 10px; }.toolbar { margin-bottom: 18px; }
.filters { font-size: 13px; color: var(--muted); }
input:not([type=checkbox]) { min-width: 0; min-height: 38px; border: 1px solid var(--line); background: var(--subtle); color: var(--ink); padding: 5px 10px; border-radius: var(--radius-md); font-size: 13px; }
input[type=checkbox] { width: 16px; height: 16px; }
.group-panel { padding: 0 18px; margin-bottom: 16px; }.group-panel header { min-height: 56px; }
h2 { margin: 0; }
h2 button { font-size: 14.5px; font-weight: 700; color: var(--ink); padding-left: 2px; }
li, .empty { border-top:1px solid var(--line); } li { display:flex; align-items:center; padding-left:calc(var(--depth) * 20px); }
.empty, .folder { padding:14px 5px; }.empty, .folder, .branch, .arrow, .secondary, .kind { font-size:13px; color:var(--muted); }
.folder, .edit-row { min-width:0; flex:1; }.edit-row { text-align:left; color:var(--ink); font-weight:400; padding:12px 5px; gap:10px; }
.branch, .arrow { flex:none; }.identity { flex:1; min-width:0; }.kind, .badge { margin-left:6px; }.badge { font-size:12px; color:var(--muted); background:var(--bg); border-radius:999px; padding:2px 7px; }
.identity small, .numbers small, .description small { display:block; }.numbers { max-width:46%; text-align:right; }.numbers :deep(.money) { font-size:15px; margin:0; }.numbers small :deep(.money) { display:inline; font-size:inherit; color:inherit; font-weight:500; }
.child { font-size:13px; gap:4px; margin-left:8px; }
.accounts :deep(.shade), .accounts :deep(.drawer) { position:fixed; inset:0; z-index:35; }.accounts :deep(.shade) { background:rgba(29,29,31,.42); backdrop-filter:blur(4px); }
.accounts :deep(.drawer) { left:auto; width:480px; background:var(--surface); overflow:auto; overscroll-behavior:contain; padding:22px 26px; border-left:1px solid var(--line); box-shadow:var(--shadow-lg); }
.accounts :deep(.drawer h2) { font-size:20px; margin:0; }.accounts :deep(.drawer > header) { display:flex; align-items:center; justify-content:space-between; gap:12px; }.accounts :deep(.drawer > header > button) { flex:none; width:36px; min-height:36px; padding:0; border-radius:10px; color:var(--muted); }.accounts :deep(.drawer > header > button:hover) { background:var(--subtle); color:var(--ink); }.description, aside { margin:6px 0 20px; color:var(--muted); }
fieldset { min-width:0; display:grid; gap:16px; }fieldset label:not(.choice), fieldset .field { display:grid; gap:6px; min-width:0; }fieldset input:not([type=checkbox]) { width:100%; }fieldset small { margin:-10px 0 0; }
.pair { display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:12px; }aside { padding:12px; background:var(--bg); border-radius:12px; margin-top:20px; }footer { margin-top:24px; }footer .primary { margin-left:auto; }
@media(max-width:1279px) { .accounts :deep(.drawer) { width:440px; } }
@media(max-width:767px) {
  .toolbar { margin-bottom:14px; }.filters { font-size:13px; gap:6px 12px; }.filters label { gap:5px; min-height:36px; }.filters input[type=date] { padding:4px; min-height:36px; }
  .group-panel { padding:0 10px; } .group-panel header { display:flex; align-items:center; justify-content:space-between; gap:8px; min-height:48px; } .group-panel header > button { white-space:nowrap; flex:none; } li { padding-left:calc(var(--depth) * 8px); padding-right:4px; }
  .edit-row { gap:5px; padding:12px 2px; }.identity strong { display:block; font-size:13.5px; }.identity .badge { display:inline-block; margin:3px 4px 0 0; white-space:nowrap; }.identity .kind { display:inline-block; margin:3px 0 0; font-size:12px; }
  .identity small { font-size:11.5px; }.numbers { max-width:47%; flex:0 1 auto; min-width:0; }.numbers :deep(.money) { font-size:13px; }.numbers small { font-size:11px; }
  .child { flex:none; width:32px; min-width:32px; min-height:32px; padding:0; margin-left:4px; border-radius:10px; background:var(--subtle); color:var(--muted); }
  .child:hover:not(:disabled) { background:var(--hover); color:var(--ink); }.child span, .arrow { display:none; }
  .kind { display:block; margin:0; }
  .accounts :deep(.drawer) { top:auto; width:100%; max-height:92dvh; border-left:none; border-radius:24px 24px 0 0; padding:14px 18px 0; }
  .accounts :deep(.drawer)::before { content:''; width:42px; height:5px; border-radius:999px; background:var(--line-strong); margin:0 auto 8px; }
  .accounts :deep(.drawer form) { display:flex; flex-direction:column; min-height:0; }
  .accounts :deep(.drawer footer) { position:sticky; bottom:0; z-index:2; margin:12px -18px 0; padding:12px 18px max(14px,env(safe-area-inset-bottom)); background:var(--surface); border-top:1px solid var(--line); }
  .accounts :deep(.drawer fieldset input:not([type=checkbox])), fieldset input { font-size:16px; min-height:44px; }
}
</style>
