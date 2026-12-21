import { ref } from 'vue'
import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import HomePage from './HomePage.vue'
import { usePreferences } from './preferences'
import { SHELL_KEY } from './shell'
import type { TransactionView } from './transactions'

const txNoMemo: TransactionView = {
  id: 'tx-empty', tx_date: '2026-12-11', flag: '*', tx_kind: 'expense', is_complex: false,
  payee: null, narration: '   ', tags: [], links: [], content_hash: 'hash-e',
  postings: [
    { account: 'Expenses:Shopping', account_alias: '购物', root_type: 'Expenses', amount: '88', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
    { account: 'Liabilities:CreditCard', account_alias: '信用卡', root_type: 'Liabilities', amount: '-88', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
  ],
  refund_summary: null,
}

const txWithMemo: TransactionView = {
  id: 'tx-1', tx_date: '2026-12-10', flag: '*', tx_kind: 'expense', is_complex: false,
  payee: '苹果官网', narration: '保护壳', tags: [], links: [], content_hash: 'hash-1',
  postings: [
    { account: 'Expenses:Shopping', account_alias: '购物', root_type: 'Expenses', amount: '299', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
    { account: 'Liabilities:CreditCard', account_alias: '信用卡', root_type: 'Liabilities', amount: '-299', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
  ],
  refund_summary: null,
}

function mockHomeApi() {
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string) => {
    if (url.startsWith('/api/v1/reports/summary')) {
      return Response.json({
        income: '10000',
        expenses: '387',
        net_assets: '50000',
        operating_currency: 'CNY',
        missing_exchange_rates: [],
      })
    }
    if (url.startsWith('/api/v1/transactions?')) {
      return Response.json({ operating_currency: 'CNY', items: [txNoMemo, txWithMemo], next_cursor: null, has_more: false })
    }
    if (url.startsWith('/api/v1/budgets/')) return Response.json({})
    if (url.startsWith('/api/v1/recurring/runs')) return Response.json({ runs: [] })
    if (url.startsWith('/api/v1/reimbursements')) return Response.json({ items: [], open_totals: {} })
    if (url.startsWith('/api/v1/reports/trend')) return Response.json({ series: [] })
    if (url.startsWith('/api/v1/reports/daily-net')) return Response.json({ days: [] })
    return Response.json({})
  }))
}

function mockMatchMedia(mobile: boolean) {
  vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
    matches: mobile,
    media: '(max-width: 767px)',
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })))
}

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('HomePage recent transactions', () => {
  it('matches TransactionsPage column order on desktop and renders empty memo when blank', async () => {
    mockMatchMedia(false)
    mockHomeApi()
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(HomePage, {
      global: {
        plugins: [pinia],
        mocks: { $router: { push: vi.fn() } },
      },
    })
    await flushPromises()

    const headers = page.findAll('.mini-tx-table thead th').map(th => th.text().trim())
    expect(headers).toEqual(['日期', '类型', '分类与账户', '金额', '商户与备注'])

    const rows = page.findAll('.mini-tx-table tbody tr')
    const firstRowCells = rows[0]!.findAll('td')
    expect(firstRowCells[0]!.text().trim()).toBe('12-11')
    expect(firstRowCells[1]!.text().trim()).toBe('支出')
    expect(firstRowCells[2]!.text().trim()).toBe('购物 · 信用卡')
    expect(firstRowCells[4]!.text().trim()).toBe('')

    const secondRowCells = rows[1]!.findAll('td')
    expect(secondRowCells[2]!.text().trim()).toBe('购物 · 信用卡')
    expect(secondRowCells[4]!.find('.row-title').text().trim()).toBe('苹果官网')
    expect(secondRowCells[4]!.find('.row-sub').text().trim()).toBe('· 保护壳')
    expect(page.text()).not.toContain('无备注')
  })

  it('shows accounts first and omits empty memo on mobile', async () => {
    mockMatchMedia(true)
    mockHomeApi()
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(HomePage, {
      global: {
        plugins: [pinia],
        mocks: { $router: { push: vi.fn() } },
      },
    })
    await flushPromises()

    const rows = page.findAll('.mob-tx-row')
    expect(rows).toHaveLength(2)

    expect(rows[0]!.find('.tx-title-ellipsis').text().trim()).toBe('购物 · 信用卡')
    expect(rows[0]!.find('.tx-sub-ellipsis').text().replace(/\s+/g, ' ').trim()).toBe('12-11')

    expect(rows[1]!.find('.tx-title-ellipsis').text().trim()).toBe('购物 · 信用卡')
    expect(rows[1]!.find('.tx-sub-ellipsis').text().replace(/\s+/g, ' ').trim()).toBe('12-10 · 苹果官网 · 保护壳')
    expect(page.text()).not.toContain('无备注')
  })

  it('reuses shell badge counts without duplicate reimbursements or recurring fetches', async () => {
    mockMatchMedia(false)
    mockHomeApi()
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(HomePage, {
      global: {
        plugins: [pinia],
        mocks: { $router: { push: vi.fn() } },
        provide: {
          [SHELL_KEY]: {
            appVersion: ref('5.0.2'),
            templates: ref([]),
            ledgerTick: ref(0),
            lastNotice: ref(''),
            activeMonth: ref('2026-12'),
            operatingCurrency: ref('CNY'),
            openReimbCount: ref(2),
            openReimbTotals: ref({ CNY: '300' }),
            pendingRecCount: ref(1),
            shiftMonth: vi.fn(),
            openComposer: vi.fn(),
            openTemplateManager: vi.fn(),
            reloadTemplates: vi.fn(),
          },
        },
      },
    })
    await flushPromises()

    const calledUrls = (globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0]))
    expect(calledUrls.some(u => u.startsWith('/api/v1/reimbursements'))).toBe(false)
    expect(calledUrls.some(u => u.startsWith('/api/v1/recurring/runs'))).toBe(false)
    expect(page.text()).toContain('待报销 / AA')
    expect(page.text()).toContain('周期记账待确认')
  })
})
