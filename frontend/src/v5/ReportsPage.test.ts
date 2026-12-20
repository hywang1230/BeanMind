import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ReportsPage from './ReportsPage.vue'
import { usePreferences } from './preferences'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('ReportsPage', () => {
  it('renders daily net calendar, deterministic monthly review, trial balance fx diff, and masks in privacy mode', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string) => {
      if (url.startsWith('/api/v1/reports/daily-net')) {
        return Response.json({
          year_month: '2026-12', operating_currency: 'CNY',
          days: [{ date: '2026-12-01', income: '1000', expenses: '200', net: '800' }],
          missing_exchange_rates: [],
        })
      }
      if (url.startsWith('/api/v1/reports/trend')) {
        return Response.json({
          operating_currency: 'CNY',
          series: [{ year_month: '2026-12', income: '1000', expenses: '200', savings: '800', net_assets: '5800' }],
          missing_exchange_rates: [],
        })
      }
      if (url.startsWith('/api/v1/reports/monthly-review')) {
        return Response.json({
          year_month: '2026-12', previous_month: '2026-11', operating_currency: 'CNY',
          income: '1000', expenses: '200', savings: '800', savings_rate: '0.8',
          expense_mom_rate: '-0.2', income_mom_rate: '0.1',
          top_categories: [{ account: 'Expenses:Food', alias: '餐饮', amount: '200', share: '1' }],
          top_payees: [{ payee: '星巴克', count: 3, amount: '200' }],
          missing_exchange_rates: [],
        })
      }
      if (url.startsWith('/api/v1/reports/statements')) {
        return Response.json({
          kind: 'trial_balance', view: 'converted', first: '2026-12-01', last: '2026-12-31',
          operating_currency: 'CNY',
          sections: [
            {
              key: 'assets', label: '资产', converted_total: '5800', original_totals: { CNY: '5800' },
              rows: [{ account: 'Assets:Bank:Savings', alias: '工资卡', root_type: 'Assets', converted: '5800', balances: { CNY: '5800' } }],
            },
          ],
          totals: { balance_check: '0' },
          fx_translation_diff: '12.5',
          missing_exchange_rates: [],
        })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const prefs = usePreferences(pinia)
    prefs.hidden = false
    const page = mount(ReportsPage, { global: { plugins: [pinia] } })
    await flushPromises()
    expect(page.text()).toContain('800')
    expect(page.text()).toContain('5800.00')

    // Privacy mode masks calendar and amounts
    prefs.hidden = true
    await flushPromises()
    expect(page.text()).toContain('••••')
    expect(page.text()).not.toContain('5800.00')
    prefs.hidden = false
    await flushPromises()

    // Switch to deterministic review
    await page.findAll('[role="tab"]').find(b => b.text() === '月度复盘')!.trigger('click')
    await flushPromises()
    expect(page.text()).toContain('80.00%')
    expect(page.text()).toContain('星巴克')

    // Switch to statements -> trial balance shows explicit FX translation diff
    await page.findAll('[role="tab"]').find(b => b.text() === '三大财务表')!.trigger('click')
    await flushPromises()
    await page.findAll('[role="tab"]').find(b => b.text() === '试算平衡表')!.trigger('click')
    await flushPromises()
    expect(page.text()).toContain('外币折算差额')
    expect(page.text()).toContain('CNY 12.50')
  })
})
