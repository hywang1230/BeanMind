import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import BudgetsPage from './BudgetsPage.vue'
import CurrenciesRatesPage from './CurrenciesRatesPage.vue'
import { usePreferences } from './preferences'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('BudgetsPage', () => {
  it('displays missing exchange rate warning and surfaces overlap error from backend', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/budgets/') && (!init || !init.method)) {
        return Response.json({
          year_month: '2026-12', currency: 'CNY', updated_at: '2026-12-01T00:00:00Z',
          total_amount: '3000', spent: null, remaining: null, percent: null, daily_available: null,
          status: 'incomplete', items: [],
          missing_exchange_rates: [{ date: '2026-12-05', currency: 'USD', amount: '100' }],
        })
      }
      if (url.startsWith('/api/v1/accounts')) {
        return Response.json({
          version: 'v1', currency: 'CNY',
          accounts: [
            { name: 'Expenses:Food', alias: '餐饮', kind: 'expense', sort_order: 1, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
            { name: 'Expenses:Transport', alias: '交通', kind: 'expense', sort_order: 2, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
          ],
        })
      }
      if (url.startsWith('/api/v1/budgets/') && init?.method === 'PUT') {
        return Response.json({ code: 'OVERLAPPING_BUDGET_PATTERN', details: { first: 'Expenses:Food', second: 'Expenses:Food' } }, { status: 422 })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(BudgetsPage, {
      global: { plugins: [pinia], mocks: { $router: { push: vi.fn() } } },
    })
    await flushPromises()
    expect(page.text()).toContain('缺少交易日汇率')
    expect(page.text()).toContain('USD')

    await page.get('button.primary').trigger('click')
    await page.findAll('button').find(b => b.text().includes('添加分类预算'))!.trigger('click')
    await page.get('input[aria-label="预算项名称 1"]').setValue('餐饮')
    await page.get('input[aria-label="预算额度 1"]').setValue('1000')
    await page.get('.pattern-chip input[type="checkbox"]').trigger('change')
    await page.get('form.edit-card').trigger('submit')
    await flushPromises()
    expect(page.text()).toContain('预算科目范围重叠')
  })
})

describe('CurrenciesRatesPage', () => {
  it('shows reference protection error when disabling an in-use currency', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/currencies' && !init?.method) {
        return Response.json({
          operating_currency: 'CNY',
          currencies: [
            { code: 'CNY', precision: 2, display_name: '人民币', symbol: '¥', is_enabled: true, sort_order: 0, is_operating: true, in_use: true },
            { code: 'USD', precision: 2, display_name: '美元', symbol: '$', is_enabled: true, sort_order: 100, is_operating: false, in_use: true },
          ],
        })
      }
      if (url === '/api/v1/exchange-rates') return Response.json({ operating_currency: 'CNY', rates: [] })
      if (url === '/api/v1/currencies/USD' && init?.method === 'PATCH') {
        return Response.json({ code: 'CURRENCY_IN_USE' }, { status: 422 })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const page = mount(CurrenciesRatesPage, { global: { plugins: [pinia] } })
    await flushPromises()
    const disableBtn = page.findAll('button').find(b => b.text() === '停用')!
    await disableBtn.trigger('click')
    await flushPromises()
    expect(page.text()).toContain('受引用保护无法停用')
  })
})
