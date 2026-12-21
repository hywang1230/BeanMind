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
  const currency = (code: string, display_name: string, is_operating = false) => ({
    code, precision: 2, display_name, symbol: code === 'CNY' ? '¥' : '$',
    is_enabled: true, sort_order: is_operating ? 0 : 100, is_operating, in_use: true,
  })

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

  it('selects rate currencies through AppleSelect with friendly hints and submits codes', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/currencies' && !init?.method) {
        return Response.json({
          operating_currency: 'CNY',
          currencies: [currency('CNY', '人民币', true), currency('USD', '美元'), currency('EUR', '欧元')],
        })
      }
      if (url === '/api/v1/exchange-rates' && !init?.method) {
        return Response.json({ operating_currency: 'CNY', rates: [] })
      }
      if (url === '/api/v1/exchange-rates' && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'fx_rate', state: 'COMPLETED', result_id: null, error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const page = mount(CurrenciesRatesPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()
    await page.findAll('button').find(b => b.text() === '汇率历史')!.trigger('click')
    await flushPromises()
    expect(page.findAll('select')).toHaveLength(0)

    const baseTrigger = page.get('[role="combobox"][aria-label="外币代码"]')
    expect(baseTrigger.text()).toContain('美元')
    await baseTrigger.trigger('click')
    await flushPromises()
    const baseOptions = page.findAll('[role="option"]').map(o => ({
      label: o.get('strong').text(),
      hint: o.find('small').text(),
    }))
    expect(baseOptions).toEqual([
      { label: 'USD', hint: '美元' },
      { label: 'EUR', hint: '欧元' },
    ])
    await page.findAll('[role="option"]').find(o => o.get('strong').text() === 'EUR')!.trigger('click')
    await flushPromises()

    await page.get('[role="combobox"][aria-label="计价币种"]').trigger('click')
    await flushPromises()
    await page.findAll('[role="option"]').find(o => o.get('strong').text() === 'USD')!.trigger('click')
    await flushPromises()
    await page.get('input[aria-label="汇率数值"]').setValue('1.1')
    await page.get('form').trigger('submit')
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/exchange-rates' && c[1]?.method === 'POST')
    expect(JSON.parse(postCall![1].body)).toMatchObject({ base_currency: 'EUR', quote_currency: 'USD', rate: '1.1' })
  })
})
