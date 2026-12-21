<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Activity,
  BarChart3,
  ChevronLeft,
  ChevronRight,
  Coins,
  Eye,
  EyeOff,
  FolderKanban,
  LayoutDashboard,
  ListOrdered,
  Menu,
  Monitor,
  Moon,
  PieChart,
  Plus,
  Receipt,
  Repeat,
  Scale,
  Search,
  Sun,
  Tags,
  Wallet,
  X,
} from 'lucide-vue-next'
import { DialogContent, DialogDescription, DialogOverlay, DialogRoot, DialogTitle } from 'reka-ui'
import PullToRefresh from './PullToRefresh.vue'
import PwaPrompt from './PwaPrompt.vue'
import SetupWizard from './SetupWizard.vue'
import TemplateManager from './TemplateManager.vue'
import TransactionComposer from './TransactionComposer.vue'
import { usePreferences } from './preferences'
import { locked } from './router'
import { SHELL_KEY } from './shell'
import type { TemplateRecord } from './transactions'

const router = useRouter()
const route = useRoute()
const prefs = usePreferences()
const status = ref<'loading' | 'empty' | 'active' | 'error'>('loading')
const appVersion = ref('')
const currency = ref<string | null>(null)
const projectionState = ref<'READY' | 'DIRTY'>('READY')
const openReimbCount = ref(0)
const openReimbTotals = ref<Record<string, string>>({})
const pendingRecCount = ref(0)

const now = new Date()
const activeMonth = ref(`${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`)
const composerOpen = ref(false)
const composerPreset = ref<TemplateRecord | null>(null)
const templateManagerOpen = ref(false)
const moreMenuOpen = ref(false)
const templates = ref<TemplateRecord[]>([])
const ledgerTick = ref(0)
const lastNotice = ref('')
let gTimer: ReturnType<typeof setTimeout> | null = null
let pendingG = false

type NavItem = {
  path: string
  icon: typeof LayoutDashboard
  label: string
  title: string
  sub: string
  badgeKey?: 'reimb' | 'rec'
  mobilePrimary: boolean
}
type NavGroup = { title: string; items: NavItem[] }

const navGroups: NavGroup[] = [
  {
    title: '日常工作',
    items: [
      { path: '/home', icon: LayoutDashboard, label: '概览', title: '账本概览', sub: '收支与待办总览', mobilePrimary: true },
      { path: '/transactions', icon: ListOrdered, label: '流水明细', title: '流水明细', sub: '游标检索与退款', mobilePrimary: true },
      { path: '/budgets', icon: PieChart, label: '预算中心', title: '预算中心', sub: '多账户组合预算', mobilePrimary: false },
      { path: '/reimbursements', icon: Receipt, label: '报销与待收', title: '报销与待收', sub: '分次部分回款核销', badgeKey: 'reimb' as const, mobilePrimary: false },
    ],
  },
  {
    title: '资产与分析',
    items: [
      { path: '/accounts', icon: Wallet, label: '账户与资产', title: '账户与资产', sub: '五大科目与信用卡', mobilePrimary: true },
      { path: '/categories', icon: Tags, label: '分类管理', title: '分类管理', sub: '收支分类树与排序', mobilePrimary: false },
      { path: '/reports', icon: BarChart3, label: '统计与报表', title: '统计与报表', sub: '日历、复盘与三大表', mobilePrimary: false },
      { path: '/tags', icon: FolderKanban, label: '标签与项目', title: '标签与项目', sub: '专项收支核算', mobilePrimary: false },
    ],
  },
  {
    title: '工具与账本',
    items: [
      { path: '/recurring', icon: Repeat, label: '周期记账', title: '周期记账', sub: '自动入账与待确认', badgeKey: 'rec' as const, mobilePrimary: false },
      { path: '/reconcile', icon: Scale, label: '逐笔对账', title: '逐笔对账', sub: '逐笔核对与运行余额', mobilePrimary: false },
      { path: '/currencies', icon: Coins, label: '币种与汇率', title: '币种与汇率', sub: '外汇局中间价与精度', mobilePrimary: false },
      { path: '/health', icon: Activity, label: '账本健康', title: '账本健康与诊断', sub: 'READY · 投影运维', mobilePrimary: false },
    ],
  },
]

const allLinks = navGroups.flatMap(g => g.items)
const moreLinks = allLinks.filter(l => !l.mobilePrimary)
const currentPageTitle = computed(() => allLinks.find(l => l.path === route.path)?.title ?? '账本概览')
const activeMonthLabel = computed(() => {
  const [y, m] = activeMonth.value.split('-')
  return `${y}年${Number(m)}月`
})
const operatingCurrency = computed(() => currency.value || 'CNY')
const operatingCurrencyName = computed(() => operatingCurrency.value === 'CNY' ? '人民币' : operatingCurrency.value)
const themeIcon = computed(() =>
  prefs.theme === 'system' ? Monitor : prefs.theme === 'dark' ? Moon : Sun,
)
const themeActionLabel = computed(() => {
  if (prefs.theme === 'system') {
    return `主题：跟随系统（当前${prefs.dark ? '深色' : '浅色'}），点击切换为浅色模式`
  }
  if (prefs.theme === 'light') return '主题：浅色模式，点击切换为深色模式'
  return '主题：深色模式，点击切换为跟随系统'
})

function shiftMonth(delta: number) {
  const [y, m] = activeMonth.value.split('-').map(Number)
  const total = (y! * 12 + (m! - 1)) + delta
  const ny = Math.floor(total / 12)
  const nm = (total % 12) + 1
  activeMonth.value = `${ny}-${String(nm).padStart(2, '0')}`
}

function go(path: string) {
  if (locked.value) return
  moreMenuOpen.value = false
  router.push(path)
}

async function reloadTemplates() {
  try {
    const res = await fetch('/api/v1/templates', { cache: 'no-store' })
    if (res.ok) templates.value = await res.json()
  } catch { /* ignore */ }
}

async function reloadShellBadges() {
  try {
    const [pRes, rRes, recRes] = await Promise.all([
      fetch('/api/v1/system/projection/status', { cache: 'no-store' }),
      fetch('/api/v1/reimbursements', { cache: 'no-store' }),
      fetch('/api/v1/recurring/runs?status=pending_confirm', { cache: 'no-store' }),
    ])
    if (pRes.ok) {
      const p = await pRes.json()
      projectionState.value = p.state === 'DIRTY' ? 'DIRTY' : 'READY'
    }
    if (rRes.ok) {
      const r = await rRes.json()
      openReimbCount.value = (r.items ?? []).filter((i: { status: string }) => i.status !== 'settled').length
      openReimbTotals.value = r.open_totals ?? {}
    }
    if (recRes.ok) {
      const rec = await recRes.json()
      pendingRecCount.value = (rec.runs ?? []).length
    }
  } catch { /* ignore */ }
}

function openComposer(preset: TemplateRecord | null = null) {
  if (locked.value || status.value !== 'active') return
  moreMenuOpen.value = false
  composerPreset.value = preset
  composerOpen.value = true
}

function openTemplateManager() {
  if (locked.value || status.value !== 'active') return
  moreMenuOpen.value = false
  templateManagerOpen.value = true
}

function onTransactionSaved() {
  lastNotice.value = '已保存记账'
  ledgerTick.value += 1
}

provide(SHELL_KEY, {
  appVersion,
  templates,
  ledgerTick,
  lastNotice,
  activeMonth,
  operatingCurrency,
  openReimbCount,
  openReimbTotals,
  pendingRecCount,
  shiftMonth,
  openComposer,
  openTemplateManager,
  reloadTemplates,
})

let refreshingShell = false

async function handlePullRefresh() {
  if (status.value !== 'active') {
    await refresh()
    return
  }
  refreshingShell = true
  ledgerTick.value += 1
  try {
    await Promise.all([reloadTemplates(), reloadShellBadges()])
  } finally {
    refreshingShell = false
  }
}

watch(ledgerTick, () => {
  if (status.value === 'active' && !refreshingShell) reloadShellBadges()
})

async function loadAppVersion() {
  try {
    const res = await fetch('/api/config', { cache: 'no-store' })
    if (!res.ok) return
    const data = await res.json()
    if (typeof data.version === 'string' && data.version) appVersion.value = data.version
  } catch { /* ignore */ }
}

async function refresh() {
  status.value = 'loading'
  try {
    const res = await fetch('/api/v1/system/bootstrap-status', { cache: 'no-store' })
    if (!res.ok) throw new Error()
    const data = await res.json()
    currency.value = data.operating_currency
    if (data.state === 'empty' || data.state === 'initialized') { status.value = 'empty'; return }
    if (data.state !== 'active') throw new Error()
    status.value = 'active'
    reloadTemplates()
    reloadShellBadges()
  } catch { status.value = 'error' }
}

function focusTxSearch() {
  if (route.path === '/transactions') {
    document.querySelector<HTMLInputElement>('input[aria-label="搜索流水"]')?.focus()
  } else {
    go('/transactions?focus=search')
  }
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (status.value !== 'active' || locked.value || composerOpen.value || templateManagerOpen.value || moreMenuOpen.value) return
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    focusTxSearch()
    return
  }
  if (event.metaKey || event.ctrlKey || event.altKey) return
  const target = event.target as HTMLElement | null
  if (target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)) return
  const k = event.key.toLowerCase()
  if (pendingG) {
    pendingG = false
    const map: Record<string, string> = { d: '/home', t: '/transactions', a: '/accounts', b: '/budgets', r: '/reports' }
    if (map[k]) {
      event.preventDefault()
      go(map[k]!)
      return
    }
  }
  if (k === 'g') {
    pendingG = true
    if (gTimer) clearTimeout(gTimer)
    gTimer = setTimeout(() => { pendingG = false }, 1000)
    return
  }
  if (k === 'n') {
    event.preventDefault()
    openComposer(null)
  }
}

onMounted(() => {
  loadAppVersion()
  refresh()
  window.addEventListener('keydown', onGlobalKeydown)
})
onBeforeUnmount(() => {
  if (gTimer) clearTimeout(gTimer)
  window.removeEventListener('keydown', onGlobalKeydown)
})
</script>
<template>
  <div class="canvas" :class="{ dark: prefs.dark, active: status === 'active' }">
    <template v-if="status !== 'active'">
      <header class="setup-topbar">
        <div class="brand-logo"><span class="brand-mark">B</span><span>BeanMind</span></div>
        <div class="flex items-center gap-1">
          <span v-if="appVersion" class="version-tag">v{{ appVersion }}</span>
          <button class="icon-action" :aria-label="prefs.hidden ? '显示金额' : '隐藏金额'" @click="prefs.hidden = !prefs.hidden">
            <component :is="prefs.hidden ? EyeOff : Eye" :size="18" />
          </button>
          <button class="icon-action" :aria-label="themeActionLabel" :title="themeActionLabel" @click="prefs.cycleTheme()">
            <component :is="themeIcon" :size="18" />
          </button>
        </div>
      </header>
      <SetupWizard v-if="status === 'empty'" :existing="currency" @ready="refresh" />
      <main v-else-if="status === 'error'" class="setup panel" role="alert">
        <h1>暂时无法读取账本</h1>
        <p class="hint">请检查服务连接和投影状态。未显示旧金额。</p>
        <button class="primary" @click="refresh">重新检查</button>
      </main>
      <p v-else class="setup">正在读取账本…</p>
    </template>

    <div v-else class="app-shell">
      <!-- PC Full-Height Left Sidebar -->
      <aside class="sidebar desktop-nav" aria-label="主导航">
        <div class="brand-row">
          <div class="brand-logo"><span class="brand-mark">B</span><span>BeanMind</span></div>
          <button
            type="button"
            class="health-pill"
            :class="{ dirty: projectionState === 'DIRTY' }"
            title="SQLite 投影与 Beancount 账本状态"
            @click="go('/health')"
          >
            <span class="health-dot" />{{ projectionState }}
          </button>
        </div>

        <button type="button" class="primary sidebar-cta" :disabled="locked" @click="openComposer(null)">
          <span class="flex items-center gap-2"><Plus :size="17" />记一笔</span>
          <span class="kbd">N</span>
        </button>

        <div v-for="group in navGroups" :key="group.title" class="nav-group">
          <div class="nav-group-label">{{ group.title }}</div>
          <button
            v-for="link in group.items"
            :key="link.path"
            type="button"
            class="nav-item"
            :title="link.label"
            :aria-label="link.label"
            :disabled="locked"
            :aria-current="route.path === link.path ? 'page' : undefined"
            @click="go(link.path)"
          >
            <span class="nav-item-main">
              <component :is="link.icon" :size="17" />
              <span class="nav-label">{{ link.label }}</span>
            </span>
            <span v-if="link.badgeKey === 'reimb' && openReimbCount > 0" class="nav-badge">{{ openReimbCount }}</span>
            <span v-if="link.badgeKey === 'rec' && pendingRecCount > 0" class="nav-badge">{{ pendingRecCount }}</span>
          </button>
        </div>

        <div class="sidebar-foot">
          <strong>经营币种：{{ operatingCurrencyName }}（{{ operatingCurrency }}）</strong>
          <span v-if="appVersion" class="sidebar-version">BeanMind v{{ appVersion }}</span>
        </div>
      </aside>

      <!-- Main Column: Topbar + Workspace -->
      <div class="main-col">
        <header class="topbar">
          <div class="topbar-left">
            <h1 class="topbar-title">{{ currentPageTitle }}</h1>
            <div class="month-switcher" aria-label="切换月份">
              <button type="button" aria-label="上个月" @click="shiftMonth(-1)"><ChevronLeft :size="15" /></button>
              <span>{{ activeMonthLabel }}</span>
              <button type="button" aria-label="下个月" @click="shiftMonth(1)"><ChevronRight :size="15" /></button>
            </div>
          </div>
          <div class="topbar-right">
            <button type="button" class="search-trigger" @click="focusTxSearch">
              <span class="flex items-center gap-2"><Search :size="14" />搜索商户、备注、标签...</span>
              <span class="kbd-light">⌘K</span>
            </button>
            <button class="icon-action" :aria-label="prefs.hidden ? '显示金额' : '隐藏金额'" @click="prefs.hidden = !prefs.hidden">
              <component :is="prefs.hidden ? EyeOff : Eye" :size="18" />
            </button>
            <button class="icon-action" :aria-label="themeActionLabel" :title="themeActionLabel" @click="prefs.cycleTheme()">
              <component :is="themeIcon" :size="18" />
            </button>
            <button class="primary top-record" :disabled="locked" @click="openComposer(null)">
              <Plus :size="16" />记一笔
            </button>
            <span v-if="appVersion" class="version-tag topbar-version">v{{ appVersion }}</span>
          </div>
        </header>

        <PullToRefresh
          :disabled="locked || composerOpen || templateManagerOpen || moreMenuOpen"
          :on-refresh="handlePullRefresh"
        >
          <main class="workspace">
            <RouterView v-slot="{ Component }">
              <component :is="Component" :key="route.path" @lock="locked = $event" />
            </RouterView>
          </main>
        </PullToRefresh>
      </div>

      <!-- Mobile Bottom 5-Slot TabBar -->
      <nav aria-label="底部导航" class="mobile-tabbar">
        <button
          :disabled="locked"
          :aria-current="route.path === '/home' ? 'page' : undefined"
          aria-label="概览"
          @click="go('/home')"
        ><LayoutDashboard :size="19" />概览</button>
        <button
          :disabled="locked"
          :aria-current="route.path === '/transactions' ? 'page' : undefined"
          aria-label="流水明细"
          @click="go('/transactions')"
        ><ListOrdered :size="19" />流水</button>
        <button class="mobile-record" aria-label="快速记一笔" :disabled="locked" @click="openComposer(null)">
          <span class="tab-add-circle"><Plus :size="22" /></span>
        </button>
        <button
          :disabled="locked"
          :aria-current="route.path === '/accounts' ? 'page' : undefined"
          aria-label="账户与资产"
          @click="go('/accounts')"
        ><Wallet :size="19" />资产</button>
        <button
          :disabled="locked"
          :aria-current="moreLinks.some(l => l.path === route.path) ? 'page' : undefined"
          aria-label="更多"
          @click="moreMenuOpen = true"
        ><Menu :size="19" />更多</button>
      </nav>

      <TransactionComposer
        v-model:open="composerOpen"
        :preset="composerPreset"
        :templates="templates"
        @saved="onTransactionSaved"
        @template-saved="reloadTemplates"
        @template-used="reloadTemplates"
        @lock="locked = $event"
      />
      <TemplateManager
        v-model:open="templateManagerOpen"
        :templates="templates"
        @changed="reloadTemplates"
      />
      <PwaPrompt />

      <DialogRoot :open="moreMenuOpen" @update:open="val => moreMenuOpen = val">
        <DialogOverlay class="more-shade" />
        <DialogContent class="more-sheet">
          <header class="more-head">
            <DialogTitle>更多功能</DialogTitle>
            <button type="button" class="icon-action" aria-label="关闭更多菜单" @click="moreMenuOpen = false"><X :size="19" /></button>
          </header>
          <DialogDescription class="more-desc">切换财务管理页面与账本工具</DialogDescription>
          <div class="more-grid">
            <button
              v-for="link in moreLinks"
              :key="link.path"
              type="button"
              class="more-tile"
              :aria-label="link.label"
              :aria-current="route.path === link.path ? 'page' : undefined"
              @click="go(link.path)"
            >
              <span class="flex items-center gap-2"><component :is="link.icon" :size="18" />{{ link.label }}</span>
              <small>{{ link.sub }}</small>
            </button>
          </div>
          <p v-if="appVersion" class="more-version">BeanMind v{{ appVersion }}</p>
        </DialogContent>
      </DialogRoot>
    </div>
  </div>
</template>
