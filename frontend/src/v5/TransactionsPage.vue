<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeftRight, Briefcase, Calendar, CheckSquare, Coins, RotateCcw, Search, ShieldAlert, ShoppingBag, X } from 'lucide-vue-next'
import { accountSelectOptions, type Account } from './accounts'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import MoneyText from './MoneyText.vue'
import TransactionDetailDrawer from './TransactionDetailDrawer.vue'
import { SHELL_KEY } from './shell'
import { useOperation } from './useOperation'
import {
  TX_KIND_LABELS,
  txAccountsSummary,
  txMemoParts,
  txMemoText,
  txPrimaryAmount,
  type TemplateRecord,
  type TransactionListResponse,
  type TransactionView,
} from './transactions'

const emit = defineEmits<{ lock: [locked: boolean] }>()
const shell = inject(SHELL_KEY, null)
const { phase: batchPhase, reset: resetBatch, submit: submitBatch, check: checkBatch, checking: checkingBatch } = useOperation()

const q = ref('')
const txKind = ref('')
const flagFilter = ref('')
const startDate = ref('')
const endDate = ref('')

const items = ref<TransactionView[]>([])
const nextCursor = ref<string | null>(null)
const hasMore = ref(false)
const loading = ref(false)
const loadingMore = ref(false)
const loadError = ref(false)

const selectedIndex = ref(-1)
const activeTxId = ref<string | null>(null)
const openInEdit = ref(false)
const searchInputRef = ref<HTMLInputElement | null>(null)

// Batch selection state
const checkedIds = ref<string[]>([])
const batchCategories = ref<Account[]>([])
const batchTargetCategory = ref('')
const batchTag = ref('')
const batchNotice = ref('')
const batchLocked = computed(() => batchPhase.value === 'saving' || batchPhase.value === 'unconfirmed')
watch(batchLocked, val => emit('lock', val), { flush: 'sync' })
watch(batchPhase, state => {
  if (state === 'completed') {
    batchNotice.value = `已完成批量更新（${checkedIds.value.length} 笔）`
    checkedIds.value = []
    batchTag.value = ''
    resetBatch()
    fetchList(false)
    if (shell) shell.ledgerTick.value += 1
  }
})

async function ensureBatchCategories() {
  if (batchCategories.value.length) return
  try {
    const res = await fetch('/api/v1/accounts', { cache: 'no-store' })
    if (res.ok) {
      const data = await res.json()
      batchCategories.value = (data.accounts ?? []).filter((a: Account) => a.active && (a.name.startsWith('Expenses:') || a.name.startsWith('Income:')))
    }
  } catch { /* ignore */ }
}

function toggleChecked(id: string) {
  const idx = checkedIds.value.indexOf(id)
  if (idx >= 0) checkedIds.value.splice(idx, 1)
  else {
    checkedIds.value.push(id)
    ensureBatchCategories()
  }
}

function runBatch(action: 'set_flag' | 'add_tag' | 'replace_category', extra: Record<string, string>) {
  if (!checkedIds.value.length || batchLocked.value) return
  batchNotice.value = ''
  submitBatch('/api/v1/transactions/batch', { ids: checkedIds.value, action, ...extra })
}

const hasFilters = computed(() => !!(q.value.trim() || txKind.value || flagFilter.value || startDate.value || endDate.value))
const quickKindTabs: Array<[string, string]> = [
  ['', '全部'],
  ['expense', '支出'],
  ['income', '收入'],
  ['transfer', '转账'],
  ['refund', '退款'],
]
const txKindOptions: SelectOption[] = [
  { value: 'expense', label: '支出' },
  { value: 'income', label: '收入' },
  { value: 'transfer', label: '转账' },
  { value: 'refund', label: '退款' },
  { value: 'split', label: '拆分' },
  { value: 'opening', label: '期初' },
]
const flagFilterOptions: SelectOption[] = [
  { value: '*', label: '已核对 (*)' },
  { value: '!', label: '待核对 (!)' },
]
const batchCategoryOptions = computed(() => accountSelectOptions(batchCategories.value))

function kindChipClass(kind: string): string {
  if (kind === 'expense' || kind === 'split') return 'expense'
  if (kind === 'income' || kind === 'refund') return 'income'
  if (kind === 'transfer') return 'transfer'
  return 'warn'
}

function txIconComponent(kind: string) {
  if (kind === 'income') return Coins
  if (kind === 'refund') return RotateCcw
  if (kind === 'transfer') return ArrowLeftRight
  if (kind.startsWith('reimb')) return Briefcase
  return ShoppingBag
}

const groupedByDate = computed(() => {
  const map = new Map<string, TransactionView[]>()
  for (const tx of items.value) {
    const arr = map.get(tx.tx_date) ?? []
    arr.push(tx)
    map.set(tx.tx_date, arr)
  }
  return [...map.entries()]
})

let controller: AbortController | null = null
let debounceTimer: ReturnType<typeof setTimeout> | null = null

function buildParams(cursor?: string | null): URLSearchParams {
  const params = new URLSearchParams({ limit: '50' })
  if (cursor) params.set('cursor', cursor)
  if (q.value.trim()) params.set('q', q.value.trim())
  if (txKind.value) params.set('tx_kind', txKind.value)
  if (flagFilter.value) params.set('flag', flagFilter.value)
  if (startDate.value) params.set('start_date', startDate.value)
  if (endDate.value) params.set('end_date', endDate.value)
  return params
}

async function fetchList(append = false) {
  if (controller) controller.abort()
  controller = new AbortController()
  const myController = controller
  if (append) loadingMore.value = true
  else loading.value = true
  loadError.value = false
  try {
    const params = buildParams(append ? nextCursor.value : null)
    const res = await fetch(`/api/v1/transactions?${params.toString()}`, {
      cache: 'no-store',
      signal: myController.signal,
    })
    if (!res.ok) throw new Error()
    const data: TransactionListResponse = await res.json()
    if (myController.signal.aborted) return
    items.value = append ? [...items.value, ...data.items] : data.items
    nextCursor.value = data.next_cursor
    hasMore.value = data.has_more
    if (!append) selectedIndex.value = items.value.length ? 0 : -1
  } catch (err) {
    if ((err as Error)?.name === 'AbortError') return
    loadError.value = true
  } finally {
    if (!myController.signal.aborted) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

function scheduleSearch() {
  if (debounceTimer) clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => fetchList(false), 200)
}

watch(q, scheduleSearch)
watch([txKind, flagFilter, startDate, endDate], () => fetchList(false))
if (shell) watch(shell.ledgerTick, () => fetchList(false))

function clearFilters() {
  q.value = ''
  txKind.value = ''
  flagFilter.value = ''
  startDate.value = ''
  endDate.value = ''
}

function openDetail(tx: TransactionView, edit = false) {
  openInEdit.value = edit
  activeTxId.value = tx.id
}

function onDuplicate(preset: TemplateRecord) {
  activeTxId.value = null
  shell?.openComposer(preset)
}

function onChanged() {
  fetchList(false)
  if (shell) shell.ledgerTick.value += 1
}

function onKeydown(event: KeyboardEvent) {
  if (activeTxId.value) return
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    searchInputRef.value?.focus()
    return
  }
  const target = event.target as HTMLElement | null
  if (target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable || target.closest('.apple-select'))) return
  if (!items.value.length) return
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    selectedIndex.value = Math.min(items.value.length - 1, selectedIndex.value + 1)
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    selectedIndex.value = Math.max(0, selectedIndex.value - 1)
  } else if (event.key === 'Enter' && selectedIndex.value >= 0) {
    event.preventDefault()
    openDetail(items.value[selectedIndex.value]!, false)
  } else if ((event.key === 'e' || event.key === 'E') && selectedIndex.value >= 0) {
    event.preventDefault()
    openDetail(items.value[selectedIndex.value]!, true)
  }
}

onMounted(() => {
  fetchList(false)
  window.addEventListener('keydown', onKeydown)
  if (typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('focus') === 'search') {
    setTimeout(() => searchInputRef.value?.focus(), 40)
  }
})
onBeforeUnmount(() => {
  if (debounceTimer) clearTimeout(debounceTimer)
  if (controller) controller.abort()
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <section class="tx-page">
    <div class="filter-bar" role="region" aria-label="筛选条件">
      <div class="search-box">
        <Search :size="15" class="search-icon" />
        <input
          ref="searchInputRef"
          v-model="q"
          type="search"
          placeholder="搜索商户、备注、账户、标签…"
          aria-label="搜索流水"
        />
        <button v-if="q" type="button" class="clear-x" aria-label="清空搜索词" @click="q = ''"><X :size="14" /></button>
      </div>

      <div class="seg-tabs" role="group" aria-label="快速类型切换">
        <button
          v-for="[k, lbl] in quickKindTabs"
          :key="k"
          type="button"
          :class="{ active: txKind === k }"
          @click="txKind = k"
        >{{ lbl }}</button>
      </div>

      <div class="filter-select">
        <AppleSelect
          v-model="txKind"
          aria-label="按类型筛选"
          placeholder="全部类型"
          empty-label="全部类型"
          :options="txKindOptions"
          :searchable="false"
        />
      </div>
      <div class="filter-select">
        <AppleSelect
          v-model="flagFilter"
          aria-label="按核对状态筛选"
          placeholder="全部状态"
          empty-label="全部状态"
          :options="flagFilterOptions"
          :searchable="false"
        />
      </div>
      <label class="date-field" :class="{ empty: !startDate }">
        <span class="date-display" aria-hidden="true">{{ startDate || '开始日期' }}</span>
        <Calendar :size="14" class="date-icon" aria-hidden="true" />
        <input v-model="startDate" type="date" aria-label="开始日期" class="compact-date" />
      </label>
      <label class="date-field" :class="{ empty: !endDate }">
        <span class="date-display" aria-hidden="true">{{ endDate || '结束日期' }}</span>
        <Calendar :size="14" class="date-icon" aria-hidden="true" />
        <input v-model="endDate" type="date" aria-label="结束日期" class="compact-date" />
      </label>
      <button v-if="hasFilters" type="button" class="secondary-btn reset-btn" @click="clearFilters">清空筛选</button>
    </div>

    <div v-if="items.length" class="tx-summary-bar">
      <span>当前已加载 <strong>{{ items.length }}</strong> 笔（游标分页 · 精确检索）</span>
      <span class="c-muted desktop-only">快捷键：↑/↓ 选行 · Enter 详情 · E 编辑 · ⌘K 搜索</span>
    </div>

    <p v-if="batchNotice" class="eyebrow" role="status">{{ batchNotice }}</p>
    <section v-if="checkedIds.length" class="panel batch-bar" aria-label="批量操作工具栏">
      <strong><CheckSquare :size="15" />已选 {{ checkedIds.length }} 笔</strong>
      <button type="button" class="batch-flag" :disabled="batchLocked" @click="runBatch('set_flag', { flag: '*' })">标已核对 (*)</button>
      <button type="button" class="batch-flag" :disabled="batchLocked" @click="runBatch('set_flag', { flag: '!' })">标待核对 (!)</button>
      <div class="batch-group">
        <div class="batch-select">
          <AppleSelect
            v-model="batchTargetCategory"
            aria-label="批量目标分类"
            placeholder="改分类…"
            empty-label="改分类…"
            :options="batchCategoryOptions"
          />
        </div>
        <button type="button" :disabled="batchLocked || !batchTargetCategory" @click="runBatch('replace_category', { to_account: batchTargetCategory })">应用分类</button>
      </div>
      <div class="batch-group">
        <input v-model="batchTag" placeholder="ASCII标签" aria-label="批量标签" />
        <button type="button" :disabled="batchLocked || !batchTag.trim()" @click="runBatch('add_tag', { tag: batchTag.trim() })">加标签</button>
      </div>
      <button type="button" class="batch-clear" :disabled="batchLocked" @click="checkedIds = []">取消选择</button>
    </section>
    <aside v-if="batchPhase === 'unconfirmed'" class="panel" role="alert">
      批量写入结果未确认，请勿重复提交。
      <button type="button" :disabled="checkingBatch" @click="checkBatch">核对提交结果</button>
    </aside>

    <aside v-if="loadError" class="panel" role="alert">
      暂时无法读取流水，请检查服务连接或账本投影。
      <button type="button" @click="fetchList(false)">重新加载</button>
    </aside>

    <p v-else-if="loading && !items.length" class="muted" role="status">正在加载流水…</p>

    <section v-else-if="!items.length" class="panel empty-state">
      <p>{{ hasFilters ? '没有符合筛选条件的交易。' : '还没有任何流水记录。' }}</p>
      <button v-if="hasFilters" type="button" class="primary" @click="clearFilters">清空筛选条件</button>
      <button v-else-if="shell" type="button" class="primary" @click="shell.openComposer(null)">记第一笔</button>
    </section>

    <template v-else>
      <!-- Desktop high-density table -->
      <div class="panel table-wrap desktop-only">
        <table class="tx-table">
          <thead>
            <tr>
              <th class="chk-col">选</th>
              <th>日期</th>
              <th>类型</th>
              <th>分类与账户</th>
              <th class="num">金额</th>
              <th>商户与备注</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="(tx, idx) in items"
              :key="tx.id"
              :class="{ selected: idx === selectedIndex }"
              tabindex="0"
              @click="selectedIndex = idx; openDetail(tx)"
              @keydown.enter="openDetail(tx)"
            >
              <td class="chk-col" @click.stop>
                <input
                  v-if="!tx.is_complex"
                  type="checkbox"
                  :checked="checkedIds.includes(tx.id)"
                  :aria-label="'选择交易 ' + (txMemoParts(tx).primary || tx.id)"
                  @change="toggleChecked(tx.id)"
                />
              </td>
              <td class="date-col">
                {{ tx.tx_date }}
                <span v-if="tx.flag === '!'" class="flag-warn" title="待核对">!</span>
              </td>
              <td><span class="v5-chip" :class="kindChipClass(tx.tx_kind)">{{ TX_KIND_LABELS[tx.tx_kind] || tx.tx_kind }}</span></td>
              <td class="account-cell">{{ txAccountsSummary(tx) }}</td>
              <td class="num" :class="tx.tx_kind">
                <span class="amt-line">
                  <span v-if="txPrimaryAmount(tx).sign">{{ txPrimaryAmount(tx).sign }}</span>
                  <MoneyText :value="txPrimaryAmount(tx).amount" :currency="txPrimaryAmount(tx).currency" />
                </span>
              </td>
              <td class="memo-cell">
                <div v-if="txMemoParts(tx).primary || tx.is_complex || tx.refund_summary" class="main-text">
                  <strong v-if="txMemoParts(tx).primary">{{ txMemoParts(tx).primary }}</strong>
                  <span v-if="txMemoParts(tx).secondary" class="narr-inline">· {{ txMemoParts(tx).secondary }}</span>
                  <span v-if="tx.is_complex" class="v5-chip warn"><ShieldAlert :size="11" />复杂</span>
                  <span v-if="tx.refund_summary" class="v5-chip income"><RotateCcw :size="11" />含退款</span>
                </div>
                <div v-if="tx.tags.length || tx.links.length" class="tag-strip">
                  <span v-for="t in tx.tags" :key="t" class="v5-chip">#{{ t }}</span>
                  <span v-for="l in tx.links" :key="l" class="v5-chip brand mono">^{{ l }}</span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Mobile date-grouped card stream -->
      <div class="mobile-only card-stream">
        <section v-for="[dayStr, dayItems] in groupedByDate" :key="dayStr" class="day-group">
          <div class="day-head">
            <h2 class="day-title">{{ dayStr }}</h2>
            <span class="c-muted">{{ dayItems.length }} 笔</span>
          </div>
          <div class="panel day-card">
            <div v-for="tx in dayItems" :key="tx.id" class="tx-card-wrap">
              <input
                v-if="!tx.is_complex"
                type="checkbox"
                class="mobile-chk"
                :checked="checkedIds.includes(tx.id)"
                :aria-label="'勾选 ' + (txMemoParts(tx).primary || tx.id)"
                @change="toggleChecked(tx.id)"
              />
              <button
                type="button"
                class="tx-card-row"
                @click="openDetail(tx)"
              >
                <span class="mob-tx-icon" :class="tx.tx_kind">
                  <component :is="txIconComponent(tx.tx_kind)" :size="16" />
                </span>
              <span class="tx-card-main">
                  <strong>{{ txAccountsSummary(tx) }}</strong>
                  <small v-if="txMemoText(tx)">{{ txMemoText(tx) }}</small>
                  <span v-if="tx.is_complex || tx.refund_summary || tx.tags.length" class="card-badges">
                    <span v-if="tx.is_complex" class="v5-chip warn">复杂</span>
                    <span v-if="tx.refund_summary" class="v5-chip income">含退款</span>
                    <span v-for="t in tx.tags" :key="t" class="v5-chip">#{{ t }}</span>
                  </span>
                </span>
                <span class="tx-card-amt" :class="tx.tx_kind">
                  <span v-if="txPrimaryAmount(tx).sign">{{ txPrimaryAmount(tx).sign }}</span>
                  <MoneyText :value="txPrimaryAmount(tx).amount" :currency="txPrimaryAmount(tx).currency" />
                </span>
              </button>
            </div>
          </div>
        </section>
      </div>

      <div v-if="hasMore" class="load-more">
        <button type="button" :disabled="loadingMore" @click="fetchList(true)">
          {{ loadingMore ? '加载中…' : '加载更多流水' }}
        </button>
      </div>
    </template>

    <TransactionDetailDrawer
      :tx-id="activeTxId"
      :initial-edit="openInEdit"
      @close="activeTxId = null"
      @select="id => { openInEdit = false; activeTxId = id }"
      @changed="onChanged"
      @duplicate="onDuplicate"
      @template-saved="shell?.reloadTemplates()"
      @lock="emit('lock', $event)"
    />
  </section>
</template>

<style scoped>
.tx-page { display: grid; gap: 16px; }
.filter-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 12px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-lg); box-shadow: var(--shadow-sm); }
.search-box { position: relative; display: flex; align-items: center; flex: 1 1 220px; min-width: 180px; }
.search-icon { position: absolute; left: 11px; color: var(--muted-2); pointer-events: none; }
.search-box input {
  width: 100%; min-height: 40px; padding: 6px 32px 6px 32px;
  border: 1px solid var(--line); border-radius: var(--radius-md);
  background: var(--subtle); color: var(--ink); font-size: 13.5px;
}
.clear-x { position: absolute; right: 3px; min-height: 28px; width: 28px; padding: 0; color: var(--muted); }
.filter-select { flex: 0 1 132px; min-width: 112px; }
.date-field {
  position: relative; display: inline-flex; align-items: center; justify-content: space-between; gap: 6px;
  min-height: 36px; min-width: 128px; padding: 5px 10px;
  border: 1px solid var(--line); border-radius: var(--radius-md);
  background: var(--surface); color: var(--ink); font-size: 12.5px; cursor: pointer;
  box-sizing: border-box;
}
.date-field.empty .date-display { color: var(--muted-2); }
.date-field:focus-within { outline: 2px solid var(--accent); outline-offset: 2px; border-color: var(--accent); }
.date-display { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.date-icon { flex: none; color: var(--muted-2); pointer-events: none; }
.compact-date {
  position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; margin: 0;
}
.compact-date::-webkit-calendar-picker-indicator {
  position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; padding: 0; opacity: 0; cursor: pointer;
}
.reset-btn { min-height: 36px; font-size: 12.5px; padding: 5px 10px; }
.tx-summary-bar {
  display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap;
  gap: 8px; padding: 0 4px; font-size: 12.5px; color: var(--muted);
}
.muted { color: var(--muted); font-size: 13.5px; }
.empty-state { display: grid; gap: 12px; justify-items: center; padding: 32px 18px; text-align: center; }
.table-wrap { padding: 0; overflow-x: auto; }
.tx-table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
.tx-table th {
  text-align: left; font-size: 12px; color: var(--muted-2); font-weight: 600;
  padding: 12px; background: var(--subtle); border-bottom: 1px solid var(--line);
}
.tx-table td { padding: 12px; border-bottom: 1px solid var(--line); vertical-align: middle; }
.tx-table tbody tr { cursor: pointer; transition: background .1s; }
.tx-table tbody tr:hover { background: var(--hover); }
.tx-table tbody tr.selected { background: var(--soft); }
.tx-table tbody tr:last-child td { border-bottom: none; }
.tx-table th.num, .tx-table td.num { text-align: right; white-space: nowrap; padding-right: 20px; }
.date-col { white-space: nowrap; color: var(--muted-2); font-size: 12.5px; }
.flag-warn {
  display: inline-block; margin-left: 4px; width: 16px; height: 16px; line-height: 16px;
  text-align: center; border-radius: 999px; background: var(--warn-soft); color: var(--warn); font-weight: 700; font-size: 11px;
}
.main-text { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 13.5px; }
.narr-inline { color: var(--muted); font-weight: 400; font-size: 12.5px; }
.tag-strip { display: flex; gap: 4px; flex-wrap: wrap; }
.main-text + .tag-strip { margin-top: 4px; }
.account-cell { color: var(--ink); font-size: 13.5px; font-weight: 500; }
.amt-line { display: inline-flex; align-items: baseline; gap: 2px; font-weight: 700; }
.amt-line :deep(.money), .tx-card-amt :deep(.money) { display: inline; font-size: 13.5px; margin: 0; color: inherit; }
.expense, .split { color: var(--expense); }
.income, .refund { color: var(--income); }
.transfer { color: var(--transfer); }
.load-more { display: flex; justify-content: center; padding-top: 4px; }
.mobile-only { display: none; }
.day-group { display: grid; gap: 6px; }
.day-head { display: flex; justify-content: space-between; align-items: center; padding: 4px 2px 0; font-size: 12px; }
.day-title { margin: 0; font-size: 12px; color: var(--muted-2); font-weight: 600; }
.day-card { padding: 2px 14px; display: grid; box-shadow: var(--shadow-sm); }
.tx-card-row {
  width: 100%; justify-content: space-between; text-align: left; padding: 13px 2px;
  border-radius: 0; color: var(--ink); font-weight: 400; gap: 11px;
}
.mob-tx-icon {
  width: 36px; height: 36px; border-radius: 11px; background: var(--subtle);
  display: grid; place-items: center; flex-shrink: 0;
}
.mob-tx-icon.expense, .mob-tx-icon.split { background: var(--expense-soft); color: var(--expense); }
.mob-tx-icon.income, .mob-tx-icon.refund { background: var(--income-soft); color: var(--income); }
.mob-tx-icon.transfer { background: var(--transfer-soft); color: var(--transfer); }
.tx-card-main { min-width: 0; flex: 1; display: grid; gap: 2px; }
.tx-card-main strong { font-size: 13.5px; font-weight: 600; overflow-wrap: anywhere; }
.tx-card-main small { font-size: 11.5px; color: var(--muted-2); margin-left: 0; }
.card-badges { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 2px; }
.tx-card-amt { display: inline-flex; align-items: baseline; gap: 2px; font-weight: 700; white-space: nowrap; }
.batch-bar { padding: 10px 14px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; }
.batch-bar strong { display: inline-flex; align-items: center; gap: 5px; color: var(--brand-text); }
.batch-group { display: flex; align-items: center; gap: 4px; }
.batch-select { flex: 0 1 190px; min-width: 130px; max-width: 190px; }
.batch-group input {
  min-height: 32px; padding: 4px 8px; border: 1px solid var(--line); border-radius: var(--radius-sm);
  background: var(--surface); color: var(--ink); font-size: 12.5px; max-width: 130px;
}
.chk-col { width: 34px; text-align: center; }
.tx-card-wrap { display: flex; align-items: center; gap: 8px; border-top: 1px solid var(--line); }
.tx-card-wrap:first-child { border-top: none; }
.tx-card-wrap .tx-card-row { border-top: none; flex: 1; }
.mobile-chk { flex: none; width: 17px; height: 17px; }
@media (max-width: 767px) {
  .tx-page { gap: 14px; }
  .mobile-only { display: grid; gap: 14px; }
  .filter-bar { padding: 10px; border-radius: 16px; }
  .search-box { flex-basis: 100%; }
  .search-box input { font-size: 16px; min-height: 44px; }
  .seg-tabs { width: 100%; justify-content: space-between; }
  .seg-tabs button { flex: 1; }
  .filter-select { flex: 1 1 120px; }
  .date-field { flex: 1 1 130px; min-width: 0; min-height: 44px; padding: 6px 12px; font-size: 14px; }
  .compact-date { font-size: 16px; }
  .reset-btn { min-height: 44px; }
  .batch-select { flex: 1 1 140px; max-width: none; }
  .batch-bar { position: sticky; top: 58px; z-index: 10; box-shadow: var(--shadow-lg); padding: 10px 12px; gap: 8px; }
  .batch-bar { gap: 8px; }
  .batch-bar strong { margin-right: auto; font-size: 12.5px; }
  .batch-flag, .batch-clear { padding: 6px 8px; min-height: 36px; font-size: 12px; white-space: nowrap; }
  .batch-flag { order: 1; }
  .batch-clear { order: 2; }
  .batch-group { order: 3; flex: 1 1 100%; display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
  .batch-group button { min-height: 44px; white-space: nowrap; }
  .batch-group input { max-width: none; width: 100%; min-height: 44px; font-size: 16px; }
  .day-group { gap: 7px; }
  .day-head { padding: 2px 4px 0; }
  .day-card { padding: 2px 14px; border-radius: 18px; }
  .tx-card-row { padding: 13px 0; gap: 10px; }
  .tx-card-row:active { background: transparent; }
}
</style>
