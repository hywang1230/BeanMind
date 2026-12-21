import { createPinia } from 'pinia'
import { ref } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import HealthPage from './HealthPage.vue'
import ReconcileWorkbenchPage from './ReconcileWorkbenchPage.vue'
import { usePreferences } from './preferences'
import { SHELL_KEY } from './shell'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('ReconcileWorkbenchPage', () => {
  it('toggles transaction flag and commits balance assertion when diff is zero', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/accounts') {
        return Response.json({
          version: 'v1', currency: 'CNY',
          accounts: [
            { name: 'Assets:Bank:Savings', alias: '工资卡', kind: 'bank', sort_order: 1, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: { CNY: '1000' }, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
          ],
        })
      }
      if (url.includes('/reconcile-preview')) {
        return Response.json({
          account: 'Assets:Bank:Savings', alias: '工资卡', assert_date: '2026-12-20', currency: 'CNY',
          book_balance: '1000', actual_balance: '1000', diff: '0', last_assertion: null, recent_tx_count: 1,
        })
      }
      if (url.startsWith('/api/v1/reports/account-ledger')) {
        return Response.json({
          account: 'Assets:Bank:Savings', alias: '工资卡', root_type: 'Assets', first: '2000-01-01', last: '2026-12-20',
          operating_currency: 'CNY', opening_balances: {}, period_debits: {}, period_credits: {}, closing_balances: { CNY: '1000' },
          entries: [{ transaction_id: 'tx-1', tx_date: '2026-12-10', flag: '!', payee: '咖啡', narration: '拿铁', account: 'Assets:Bank:Savings', amount: '-30', currency: 'CNY', running_balance: '1000' }],
        })
      }
      if (url.endsWith('/flag') && init?.method === 'PATCH') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'tx_flag', state: 'COMPLETED', result_id: 'tx-1', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(ReconcileWorkbenchPage, { global: { plugins: [pinia] } })
    await flushPromises()
    expect(page.findAll('select')).toHaveLength(0)
    await page.get('[role="combobox"][aria-label="对账账户"]').trigger('click')
    await flushPromises()
    const accountOptions = page.findAll('[role="option"]').map(o => ({
      label: o.get('strong').text(),
      hint: o.find('small').text(),
    }))
    expect(accountOptions).toEqual([{ label: '工资卡', hint: '银行存款 · Savings' }])
    await page.get('[role="combobox"][aria-label="对账账户"]').trigger('click')
    await flushPromises()
    expect(page.text()).toContain('咖啡')
    await page.get('input[type="checkbox"]').trigger('change')
    await flushPromises()
    const patchCall = fetch.mock.calls.find(c => c[0].endsWith('/flag'))
    expect(patchCall).toBeTruthy()
    expect(JSON.parse(patchCall![1].body)).toEqual({ flag: '*' })
  })
})

describe('HealthPage', () => {
  it('renders health diagnostics even in DIRTY state and supports rebuild', async () => {
    let state: 'DIRTY' | 'READY' = 'DIRTY'
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/system/health') {
        return Response.json({
          ledger_valid: true, ledger_error: null, operating_currency: 'CNY',
          projection_state: state, projection_version: state === 'READY' ? 2 : 1,
          drift: state === 'READY' ? 0 : 1, last_rebuilt_at: null,
          files: ['main.beancount', 'meta/accounts.bean'],
          account_count: 5, transaction_count: 3, recent_operations: [],
        })
      }
      if (url === '/api/v1/system/projection/rebuild' && init?.method === 'POST') {
        state = 'READY'
        return Response.json({ state: 'READY', projection_version: 2, operating_currency: 'CNY' })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const page = mount(HealthPage, {
      global: {
        plugins: [pinia],
        provide: { [SHELL_KEY]: { appVersion: ref('9.9.9'), ledgerTick: ref(0) } },
      },
    })
    await flushPromises()
    expect(page.text()).toContain('BeanMind v9.9.9')
    expect(page.text()).toContain('DIRTY')
    expect(page.text()).toContain('漂移文件：1')

    await page.findAll('button').find(b => b.text().includes('重建投影'))!.trigger('click')
    await flushPromises()
    expect(page.text()).toContain('READY')
    expect(page.text()).toContain('漂移文件：0')
  })
})
