import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ReconcileDrawer from './ReconcileDrawer.vue'
import RecurringPage from './RecurringPage.vue'
import type { Account } from './accounts'
import { usePreferences } from './preferences'

const cash: Account = {
  name: 'Assets:Cash', alias: '现金', kind: 'cash', sort_order: 1, active: true,
  open_date: '2020-01-01', close_date: null, currencies: [], balances: { CNY: '300' },
  credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null,
}
const food: Account = {
  ...cash, name: 'Expenses:Food', alias: '餐饮', kind: 'expense', balances: {},
}
const equity: Account = {
  ...cash, name: 'Equity:Opening-Balances', alias: '期初权益', kind: 'equity', balances: {},
}

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('ReconcileDrawer', () => {
  it('gates privacy mode, prioritizes explicit adjustment over pad on diff, and requires confirm_pad', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.includes('/reconcile-preview')) {
        return Response.json({
          account: 'Assets:Cash', alias: '现金', assert_date: '2026-12-20', currency: 'CNY',
          book_balance: '300', actual_balance: '280', diff: '-20', last_assertion: null, recent_tx_count: 1,
        })
      }
      if (url.includes('/reconcile') && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'reconcile', state: 'COMPLETED', result_id: 'tx-adj', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const prefs = usePreferences(pinia)
    prefs.hidden = true

    const wrapper = mount(ReconcileDrawer, {
      props: { account: null, allAccounts: [cash, food, equity], defaultCurrency: 'CNY' },
      global: { plugins: [pinia] },
      attachTo: document.body,
    })
    await wrapper.setProps({ account: cash })
    await flushPromises()
    expect(document.body.textContent).toContain('隐私模式已隐藏余额对账详情')

    const revealBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('临时查看')) as HTMLButtonElement
    revealBtn.click()
    await flushPromises()
    expect(document.body.textContent).toContain('记录显式固定金额调整')
    expect(document.body.textContent).toContain('计入当月消费与预算')
    expect(document.body.querySelectorAll('select')).toHaveLength(0)
    expect(document.body.querySelector('[role="combobox"][aria-label="调整对手科目"]')?.textContent).toContain('餐饮')

    const adjBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('记录显式调整并写断言')) as HTMLButtonElement
    adjBtn.click()
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0].endsWith('/reconcile'))
    expect(JSON.parse(postCall![1].body)).toMatchObject({
      strategy: 'explicit_adjustment',
      adjustment_account: 'Expenses:Food',
    })
  })

  it('switches to a valid equity account through AppleSelect when pad is expanded', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.includes('/reconcile-preview')) {
        return Response.json({
          account: 'Assets:Cash', alias: '现金', assert_date: '2026-12-20', currency: 'CNY',
          book_balance: '300', actual_balance: '280', diff: '-20', last_assertion: null, recent_tx_count: 1,
        })
      }
      if (url.includes('/reconcile') && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'reconcile', state: 'COMPLETED', result_id: 'tx-pad', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const wrapper = mount(ReconcileDrawer, {
      props: { account: null, allAccounts: [cash, food, equity], defaultCurrency: 'CNY' },
      global: { plugins: [pinia] },
      attachTo: document.body,
    })
    await wrapper.setProps({ account: cash })
    await flushPromises()
    expect(document.body.querySelectorAll('select')).toHaveLength(0)

    const moreToggle = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('pad 动态平账')) as HTMLButtonElement
    moreToggle.click()
    await flushPromises()
    const padTrigger = document.body.querySelector('[role="combobox"][aria-label="Pad 对手科目"]') as HTMLButtonElement
    expect(padTrigger.textContent).toContain('期初权益')
    padTrigger.click()
    await flushPromises()
    const padOptions = [...document.body.querySelectorAll('[role="option"]')].map(o => o.textContent ?? '')
    expect(padOptions.some(text => text.includes('期初权益') && text.includes('权益'))).toBe(true)
    ;([...document.body.querySelectorAll('[role="option"]')][0] as HTMLElement).click()
    await flushPromises()

    const confirm = document.body.querySelector('.pad-box input[type="checkbox"]') as HTMLInputElement
    confirm.click()
    await flushPromises()
    const padBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('写入 pad + balance')) as HTMLButtonElement
    padBtn.click()
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0].endsWith('/reconcile'))
    expect(JSON.parse(postCall![1].body)).toMatchObject({
      strategy: 'pad_advanced',
      adjustment_account: 'Equity:Opening-Balances',
      confirm_pad: true,
    })
  })
})

describe('RecurringPage', () => {
  it('shows full account paths and reconciles category semantics when txKind changes', async () => {
    const salary: Account = {
      ...cash, name: 'Income:Salary', alias: '工资', kind: 'income', balances: {},
    }
    const fetch = vi.fn().mockImplementation(async (url: string) => {
      if (url === '/api/v1/recurring/rules') return Response.json({ rules: [] })
      if (url === '/api/v1/recurring/runs') return Response.json({ runs: [] })
      if (url === '/api/v1/accounts') return Response.json({ version: 'v1', currency: 'CNY', accounts: [cash, food, salary] })
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const page = mount(RecurringPage, { global: { plugins: [pinia] } })
    await flushPromises()
    await page.findAll('button').find(b => b.text().includes('新建规则'))!.trigger('click')
    await flushPromises()

    expect(page.findAll('select')).toHaveLength(0)
    const openOptions = async (label: string) => {
      await page.get(`[role="combobox"][aria-label="${label}"]`).trigger('click')
      await flushPromises()
      return page.findAll('[role="option"]').map(o => ({
        label: o.get('strong').text(),
        hint: o.find('small').exists() ? o.find('small').text() : '',
      }))
    }
    const closePicker = async (label: string) => {
      await page.get(`[role="combobox"][aria-label="${label}"]`).trigger('click')
      await flushPromises()
    }
    const pickOption = async (label: string, primary: string) => {
      await page.get(`[role="combobox"][aria-label="${label}"]`).trigger('click')
      await flushPromises()
      const option = page.findAll('[role="option"]').find(o => o.get('strong').text() === primary)
      expect(option, `option ${primary}`).toBeTruthy()
      await option!.trigger('click')
      await flushPromises()
    }

    const categoryOptions = await openOptions('周期分类')
    expect(categoryOptions).toContainEqual({ label: '餐饮', hint: '支出 · Food' })
    await closePicker('周期分类')
    const accountOptions = await openOptions('周期资金账户')
    expect(accountOptions).toContainEqual({ label: '现金', hint: 'Cash' })
    await closePicker('周期资金账户')

    await pickOption('周期交易类型', '收入')
    const incomeOptions = await openOptions('周期分类')
    expect(incomeOptions).toContainEqual({ label: '工资', hint: '收入 · Salary' })
    await closePicker('周期分类')
    expect(page.get('[role="combobox"][aria-label="周期分类"]').text()).toContain('工资')

    await pickOption('周期交易类型', '转账')
    expect(page.text()).toContain('转出账户')
    expect(page.text()).toContain('转入账户')
  })

  it('renders pending confirmations and submits confirm with amount override', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/recurring/rules') return Response.json({ rules: [] })
      if (url === '/api/v1/recurring/runs') {
        return Response.json({
          runs: [
            { id: 'run-1', rule_id: 'r-1', rule_name_snap: '水电费', scheduled_date: '2026-12-15', status: 'pending_confirm', transaction_id: null, executed_at: null },
          ],
        })
      }
      if (url === '/api/v1/accounts') return Response.json({ version: 'v1', currency: 'CNY', accounts: [cash, food] })
      if (url === '/api/v1/recurring/runs/run-1/confirm' && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'recurring_post', state: 'COMPLETED', result_id: 'tx-rec', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    const page = mount(RecurringPage, { global: { plugins: [pinia] } })
    await flushPromises()
    expect(page.text()).toContain('待确认提醒（1）')
    await page.get('input[aria-label="实际金额 水电费"]').setValue('158.50')
    await page.findAll('button').find(b => b.text().includes('确认入账'))!.trigger('click')
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/recurring/runs/run-1/confirm')
    expect(JSON.parse(postCall![1].body)).toMatchObject({ amount_override: '158.50' })
  })
})
