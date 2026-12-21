<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { FolderKanban, Hash, Plus, X } from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import MoneyText from './MoneyText.vue'
import { SHELL_KEY } from './shell'
import { txAccountsSummary, txPrimaryAmount, type TransactionView } from './transactions'

type TagSummaryItem = {
  kind: 'tag' | 'link'
  slug: string
  display_name: string
  color: string | null
  tx_count: number
  expenses: string | null
  income: string | null
  net: string | null
}

type TimelineDetail = {
  kind: 'tag' | 'link'
  slug: string
  display_name: string
  operating_currency: string
  tx_count: number
  expenses: string | null
  income: string | null
  net: string | null
  transactions: TransactionView[]
}

const shell = inject(SHELL_KEY, null)
const tab = ref<'tag' | 'link'>('tag')
const operatingCurrency = ref('CNY')
const items = ref<TagSummaryItem[]>([])
const loadError = ref(false)
const notice = ref('')
const formError = ref('')

const newName = ref('')
const newSlug = ref('')
const saving = ref(false)

const timeline = ref<TimelineDetail | null>(null)
const timelineOpen = ref(false)

const visibleItems = computed(() => items.value.filter(i => i.kind === tab.value))

async function load() {
  loadError.value = false
  try {
    const res = await fetch('/api/v1/tags', { cache: 'no-store' })
    if (!res.ok) throw new Error()
    const data = await res.json()
    operatingCurrency.value = data.operating_currency
    items.value = data.items ?? []
  } catch {
    loadError.value = true
  }
}

if (shell) watch(shell.ledgerTick, load)
onMounted(load)

async function createItem() {
  if (saving.value || !newName.value.trim()) return
  saving.value = true
  formError.value = ''
  notice.value = ''
  try {
    const res = await fetch('/api/v1/tags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: tab.value,
        display_name: newName.value.trim(),
        ...(newSlug.value.trim() ? { slug: newSlug.value.trim() } : {}),
      }),
    })
    if (!res.ok) throw new Error()
    const created = await res.json()
    notice.value = `已创建「${created.display_name}」（账本标识：${tab.value === 'tag' ? '#' : '^'}${created.slug}）`
    newName.value = ''
    newSlug.value = ''
    await load()
  } catch {
    formError.value = '创建失败，自定义标识仅支持 ASCII 字母、数字、连字符和下划线。'
  } finally {
    saving.value = false
  }
}

async function openTimeline(item: TagSummaryItem) {
  timelineOpen.value = true
  timeline.value = null
  const res = await fetch(`/api/v1/tags/${item.kind}/${encodeURIComponent(item.slug)}/summary`, { cache: 'no-store' })
  if (res.ok) timeline.value = await res.json()
}
</script>

<template>
  <section class="tags-page">
    <header class="v5-toolbar">
      <p class="v5-subline">合法 ASCII 账本标识 · 中文显示名映射与专项核算</p>
      <div class="seg-tabs" role="tablist">
        <button type="button" role="tab" :aria-selected="tab === 'tag'" :class="{ active: tab === 'tag' }" @click="tab = 'tag'"><Hash :size="15" />标签 (#)</button>
        <button type="button" role="tab" :aria-selected="tab === 'link'" :class="{ active: tab === 'link' }" @click="tab = 'link'"><FolderKanban :size="15" />项目 (^)</button>
      </div>
    </header>

    <p v-if="notice" class="eyebrow" role="status">{{ notice }}</p>
    <aside v-if="formError" class="warn-box" role="alert">{{ formError }}</aside>
    <aside v-if="loadError" class="panel" role="alert">暂时无法读取标签与项目，请检查账本投影。</aside>

    <form class="panel create-form" @submit.prevent="createItem">
      <h2><Plus :size="17" />新建{{ tab === 'tag' ? '标签' : '项目' }}</h2>
      <div class="row-2">
        <label class="field">
          <span>中文显示名</span>
          <input v-model="newName" required maxlength="40" :placeholder="tab === 'tag' ? '如：出差 / 聚餐' : '如：日本旅行 / 装修'" aria-label="显示名称" />
        </label>
        <label class="field">
          <span>ASCII 账本标识（留空自动生成）</span>
          <input v-model="newSlug" maxlength="60" :placeholder="tab === 'tag' ? '如 business-trip' : '如 japan-2026'" aria-label="ASCII标识" />
        </label>
      </div>
      <button type="submit" class="primary" :disabled="saving || !newName.trim()">创建{{ tab === 'tag' ? '标签' : '项目' }}</button>
    </form>

    <p v-if="!visibleItems.length" class="panel muted">暂无{{ tab === 'tag' ? '标签' : '项目' }}，可在上方新建后在记账中勾选。</p>

    <section v-else class="grid-cards">
      <button v-for="item in visibleItems" :key="item.kind + item.slug" type="button" class="panel tag-card" @click="openTimeline(item)">
        <div class="card-top">
          <strong>{{ item.display_name }}</strong>
          <span class="slug-badge">{{ item.kind === 'tag' ? '#' : '^' }}{{ item.slug }}</span>
        </div>
        <small>{{ item.tx_count }} 笔关联交易</small>
        <div class="stats-2">
          <span>支出 <MoneyText :value="item.expenses" :currency="operatingCurrency" /></span>
          <span>收入 <MoneyText :value="item.income" :currency="operatingCurrency" /></span>
        </div>
      </button>
    </section>

    <DialogRoot :open="timelineOpen" @update:open="val => timelineOpen = val">
      <DialogOverlay class="v5-shade" />
      <DialogContent class="v5-tag-drawer">
        <header class="drawer-head">
          <DialogTitle>{{ timeline?.display_name || '专项收支时间线' }}</DialogTitle>
          <button type="button" aria-label="关闭时间线" @click="timelineOpen = false"><X :size="20" /></button>
        </header>
        <DialogDescription class="muted" v-if="timeline">
          {{ timeline.kind === 'tag' ? '#' : '^' }}{{ timeline.slug }} · 共 {{ timeline.tx_count }} 笔交易
        </DialogDescription>
        <template v-if="timeline">
          <div class="tl-kpis">
            <div><small>专项支出</small><MoneyText :value="timeline.expenses" :currency="timeline.operating_currency" /></div>
            <div><small>专项收入</small><MoneyText :value="timeline.income" :currency="timeline.operating_currency" /></div>
            <div><small>净收支</small><MoneyText :value="timeline.net" :currency="timeline.operating_currency" /></div>
          </div>
          <p v-if="!timeline.transactions.length" class="muted">暂无关联交易。</p>
          <ul v-else class="tl-list">
            <li v-for="tx in timeline.transactions" :key="tx.id">
              <div>
                <strong>{{ tx.payee || tx.narration || '无备注' }}</strong>
                <small>{{ tx.tx_date }} · {{ txAccountsSummary(tx) }}</small>
              </div>
              <MoneyText :value="txPrimaryAmount(tx).amount" :currency="txPrimaryAmount(tx).currency" />
            </li>
          </ul>
        </template>
      </DialogContent>
    </DialogRoot>
  </section>
</template>

<style scoped>
.tags-page { max-width:1140px; display:grid; gap:18px; }
.page-head, .card-top, .drawer-head { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }
.page-head h1 { margin:4px 0 0; }
.tabs { display:flex; gap:4px; background:var(--surface); padding:4px; border:1px solid var(--line); border-radius:11px; }
.tabs button { min-height:36px; border-radius:8px; color:var(--muted); font-size:13px; }
.tabs button.active { background:var(--soft); color:var(--accent); }
.create-form { display:grid; gap:14px; background:linear-gradient(135deg,var(--surface),var(--subtle)); }
.create-form h2 { margin:0; font-size:16px; }
.create-form .primary { justify-self:start; }
.row-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.field { display:grid; gap:5px; font-size:13px; color:var(--muted); }
.field input { min-height:38px; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 10px; border-radius:9px; font-size:14px; width:100%; }
.grid-cards { display:grid; grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); gap:16px; }
.tag-card { flex-direction:column; align-items:stretch; text-align:left; gap:10px; padding:20px; color:var(--ink); font-weight:400; transition:transform .15s,border-color .15s; }
.tag-card:hover { border-color:var(--accent); transform:translateY(-1px); }
.tag-card small { margin-left:0; font-size:12px; color:var(--muted); }
.slug-badge { padding:2px 8px; border-radius:999px; font-size:12px; background:var(--bg); border:1px solid var(--line); color:var(--accent); font-weight:600; }
.stats-2 { display:flex; justify-content:space-between; gap:8px; font-size:13px; color:var(--muted); }
.stats-2 :deep(.money) { display:inline; font-size:13px; margin:0; color:var(--ink); }
.v5-shade, .v5-tag-drawer { position:fixed; inset:0; z-index:30; }
.v5-shade { background:rgba(29,29,31,.42); backdrop-filter:blur(4px); }
.v5-tag-drawer {
  left:auto; width:460px; max-width:100vw; background:var(--surface); color:var(--ink);
  overflow-y:auto; padding:18px 22px 24px; border-left:1px solid var(--line); display:grid; gap:14px; align-content:start;
}
.drawer-head h2 { margin:0; font-size:19px; }
.tl-kpis { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; padding:12px; background:var(--bg); border-radius:12px; }
.tl-kpis small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.tl-kpis :deep(.money) { font-size:15px; margin:2px 0 0; }
.tl-list li { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:10px 0; border-top:1px solid var(--line); }
.tl-list li:first-child { border-top:none; }
.tl-list small { display:block; margin-left:0; font-size:12px; color:var(--muted); }
.tl-list :deep(.money) { font-size:14px; margin:0; white-space:nowrap; }
.warn-box { padding:10px 12px; border-radius:10px; background:var(--warn-soft); color:var(--warn); font-size:13px; }
.muted { color:var(--muted); font-size:13px; margin:0; }
@media(max-width:767px) {
  .tags-page .v5-toolbar { align-items:stretch; }
  .tags-page .seg-tabs { width:100%; }
  .tags-page .seg-tabs button { flex:1; }
  .row-2 { grid-template-columns:1fr; }
  .field input { font-size:16px; min-height:44px; }
  .tag-card { padding:16px; }
  .create-form .primary { justify-self:stretch; min-height:44px; }
  .v5-tag-drawer { top:auto; width:100%; max-height:94dvh; border-left:none; border-radius:24px 24px 0 0; padding:16px 16px max(20px,env(safe-area-inset-bottom)); }
  .v5-tag-drawer::before { content:''; width:42px; height:5px; border-radius:999px; background:var(--line-strong); margin:0 auto 4px; }
}
</style>
