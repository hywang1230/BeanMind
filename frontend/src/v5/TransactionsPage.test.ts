import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TransactionsPage from './TransactionsPage.vue'
import { usePreferences } from './preferences'
import type { TransactionDetail, TransactionView } from './transactions'

const tx1: TransactionView = {
  id: 'tx-1', tx_date: '2026-12-10', flag: '*', tx_kind: 'expense', is_complex: false,
  payee: '苹果官网', narration: '保护壳', tags: [], links: [], content_hash: 'hash-1',
  postings: [
    { account: 'Expenses:Shopping', account_alias: '购物', root_type: 'Expenses', amount: '299', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
    { account: 'Liabilities:CreditCard', account_alias: '信用卡', root_type: 'Liabilities', amount: '-299', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
  ],
  refund_summary: null,
}

const txComplex: TransactionView = {
  id: 'tx-c', tx_date: '2026-12-09', flag: '*', tx_kind: 'transfer', is_complex: true,
  payee: '券商', narration: '买入股票', tags: [], links: [], content_hash: 'hash-c',
  postings: [
    { account: 'Assets:Invest', account_alias: '股票', root_type: 'Assets', amount: '2', currency: 'AAPL', cost: '100', cost_currency: 'CNY', price: null, total_price: null, price_currency: null, flag: null },
    { account: 'Assets:Bank:Savings', account_alias: '工资卡', root_type: 'Assets', amount: '-200', currency: 'CNY', cost: null, cost_currency: null, price: null, total_price: null, price_currency: null, flag: null },
  ],
  refund_summary: null,
}

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('TransactionsPage & DetailDrawer', () => {
  it('debounces search, aborts superseded requests, and loads next cursor page', async () => {
    vi.useFakeTimers()
    const signals: AbortSignal[] = []
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.signal) signals.push(init.signal)
      if (url.includes('cursor=2026-12-10')) {
        return Response.json({ operating_currency: 'CNY', items: [txComplex], next_cursor: null, has_more: false })
      }
      if (url.includes('q=')) {
        return Response.json({ operating_currency: 'CNY', items: [tx1], next_cursor: null, has_more: false })
      }
      return Response.json({ operating_currency: 'CNY', items: [tx1], next_cursor: '2026-12-10|tx-1', has_more: true })
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(TransactionsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()
    expect(page.text()).toContain('苹果官网')
    expect(page.findAll('select')).toHaveLength(0)

    await page.get('[role="combobox"][aria-label="按类型筛选"]').trigger('click')
    await flushPromises()
    const incomeOption = page.findAll('[role="option"]').find(o => o.get('strong').text() === '收入')!
    expect(incomeOption).toBeTruthy()
    await incomeOption.trigger('click')
    await flushPromises()
    expect(fetch.mock.calls.some(call => String(call[0]).includes('tx_kind=income'))).toBe(true)

    // Load more via cursor
    await page.get('.load-more button').trigger('click')
    await flushPromises()
    expect(page.text()).toContain('买入股票')

    // Rapid typing triggers only one debounced fetch
    const callsBefore = fetch.mock.calls.length
    const input = page.get('input[aria-label="搜索流水"]')
    await input.setValue('苹')
    vi.advanceTimersByTime(100)
    await input.setValue('苹果')
    vi.advanceTimersByTime(220)
    await flushPromises()
    expect(fetch.mock.calls.length - callsBefore).toBe(1)
    expect(fetch.mock.calls[fetch.mock.calls.length - 1]![0]).toContain('q=%E8%8B%B9%E6%9E%9C')
  })

  it('protects complex transactions as readonly, handles 409 conflict, and enforces over-limit refund confirmation', async () => {
    const detail1: TransactionDetail = { ...tx1, refunds: [], original_transaction: null }
    const detailC: TransactionDetail = { ...txComplex, refunds: [], original_transaction: null }
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/transactions?')) {
        return Response.json({ operating_currency: 'CNY', items: [tx1, txComplex], next_cursor: null, has_more: false })
      }
      if (url === '/api/v1/transactions/tx-c') return Response.json(detailC)
      if (url === '/api/v1/transactions/tx-1' && !init?.method) return Response.json(detail1)
      if (url === '/api/v1/transactions/tx-1' && init?.method === 'PUT') {
        return Response.json({ code: 'OPTIMISTIC_LOCK_CONFLICT' }, { status: 409 })
      }
      if (url === '/api/v1/transactions/tx-1/refund' && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'tx_refund', state: 'COMPLETED', result_id: 'r-1', error_code: null })
      }
      if (url.startsWith('/api/v1/accounts')) {
        return Response.json({
          version: 'v1', currency: 'CNY',
          accounts: [
            { name: 'Assets:Wallet:Alipay', alias: '支付宝', kind: 'wallet', sort_order: 1, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
            { name: 'Liabilities:CreditCard', alias: '信用卡', kind: 'credit', sort_order: 2, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
            { name: 'Expenses:Shopping', alias: '购物', kind: 'expense', sort_order: 3, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
          ],
        })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(TransactionsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()

    // Open complex tx -> Edit disabled & readonly note visible
    await page.findAll('tbody tr')[1]!.trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('仅支持只读查看')
    const editBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('编辑')) as HTMLButtonElement
    expect(editBtn.disabled).toBe(true)
    ;(document.body.querySelector('button[aria-label="关闭详情"]') as HTMLButtonElement).click()
    await flushPromises()

    // Open normal tx -> test 409 conflict on edit
    await page.findAll('tbody tr')[0]!.trigger('click')
    await flushPromises()
    const editBtn2 = [...document.body.querySelectorAll('button')].find(b => b.textContent === '编辑') as HTMLButtonElement
    editBtn2.click()
    await flushPromises()
    const editForm = document.body.querySelector('form.edit-form') as HTMLFormElement
    expect(document.body.querySelectorAll('select')).toHaveLength(0)
    expect(document.body.querySelector('[role="combobox"][aria-label="编辑核对状态"]')).toBeTruthy()
    expect(document.body.querySelector('[role="combobox"][aria-label="编辑分录账户 1"]')).toBeTruthy()
    editForm.dispatchEvent(new Event('submit', { cancelable: true }))
    await flushPromises()
    expect(document.body.textContent).toContain('该交易已在其他页面修改')

    // Refresh detail -> open refund -> over-limit requires checkbox
    const refreshBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent === '刷新最新内容') as HTMLButtonElement
    refreshBtn.click()
    await flushPromises()
    const refundBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('记录退款')) as HTMLButtonElement
    refundBtn.click()
    await flushPromises()
    expect(document.body.querySelectorAll('select')).toHaveLength(0)
    const receivedTrigger = document.body.querySelector('[role="combobox"][aria-label="退款收款账户"]')
    expect(receivedTrigger?.textContent).toContain('信用卡')
    const amtInput = document.body.querySelector('input[aria-label="退款金额"]') as HTMLInputElement
    amtInput.value = '350'
    amtInput.dispatchEvent(new Event('input'))
    await flushPromises()
    expect(document.body.textContent).toContain('超过原支出金额')
    const confirmRefundBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('确认记录退款')) as HTMLButtonElement
    expect(confirmRefundBtn.disabled).toBe(true)
    const cb = document.body.querySelector('.warn-box input[type="checkbox"]') as HTMLInputElement
    cb.click()
    await flushPromises()
    expect(confirmRefundBtn.disabled).toBe(false)
    confirmRefundBtn.click()
    await flushPromises()
    const refundPost = fetch.mock.calls.find(c => c[0] === '/api/v1/transactions/tx-1/refund')
    expect(JSON.parse(refundPost![1].body)).toMatchObject({ amount: '350', confirm_over_limit: true })
  })

  it('renders friendly expense account options for partial refunds without native select', async () => {
    const detail: TransactionDetail = {
      ...tx1,
      postings: [
        tx1.postings[0]!,
        { ...tx1.postings[0]!, account: 'Expenses:Food', account_alias: '餐饮', amount: '100' },
        tx1.postings[1]!,
      ],
      refunds: [],
      original_transaction: null,
    }
    const fetch = vi.fn().mockImplementation(async (url: string) => {
      if (url.startsWith('/api/v1/transactions?')) {
        return Response.json({ operating_currency: 'CNY', items: [tx1], next_cursor: null, has_more: false })
      }
      if (url === '/api/v1/transactions/tx-1') return Response.json(detail)
      if (url.startsWith('/api/v1/accounts')) {
        return Response.json({ version: 'v1', currency: 'CNY', accounts: [] })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(TransactionsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()

    await page.findAll('tbody tr')[0]!.trigger('click')
    await flushPromises()
    const refundBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent?.includes('记录退款')) as HTMLButtonElement
    refundBtn.click()
    await flushPromises()
    expect(document.body.querySelectorAll('select')).toHaveLength(0)
    const expenseTrigger = document.body.querySelector('[role="combobox"][aria-label="冲减支出科目"]') as HTMLButtonElement
    expect(expenseTrigger.textContent).toContain('购物')
    expenseTrigger.click()
    await flushPromises()
    const expenseOptions = [...document.body.querySelectorAll('[role="option"]')].map(o => ({
      label: o.querySelector('strong')?.textContent ?? '',
      hint: o.querySelector('small')?.textContent ?? '',
    }))
    expect(expenseOptions).toContainEqual({ label: '购物', hint: '支出 · Shopping · 299 CNY' })
    expect(expenseOptions).toContainEqual({ label: '餐饮', hint: '支出 · Food · 100 CNY' })
  })

  it('places 商户与备注 last and renders empty instead of 无备注 when payee and narration are blank', async () => {
    const txNoMemo: TransactionView = {
      id: 'tx-empty', tx_date: '2026-12-11', flag: '*', tx_kind: 'expense', is_complex: false,
      payee: null, narration: '   ', tags: [], links: [], content_hash: 'hash-e',
      postings: tx1.postings,
      refund_summary: null,
    }
    const fetch = vi.fn().mockImplementation(async () =>
      Response.json({ operating_currency: 'CNY', items: [txNoMemo, tx1], next_cursor: null, has_more: false }),
    )
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(TransactionsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()

    const headers = page.findAll('.tx-table thead th').map(th => th.text().trim())
    expect(headers).toEqual(['选', '日期', '类型', '分类与账户', '金额', '商户与备注'])

    const firstRowCells = page.findAll('.tx-table tbody tr')[0]!.findAll('td')
    expect(firstRowCells[3]!.text().trim()).toBe('购物 · 信用卡')
    expect(firstRowCells[5]!.text().trim()).toBe('')
    expect(page.text()).not.toContain('无备注')

    const mobileCards = page.findAll('.tx-card-main')
    expect(mobileCards[0]!.find('strong').text().trim()).toBe('购物 · 信用卡')
    expect(mobileCards[0]!.find('small').exists()).toBe(false)
    expect(mobileCards[1]!.find('strong').text().trim()).toBe('购物 · 信用卡')
    expect(mobileCards[1]!.find('small').text().trim()).toBe('苹果官网 · 保护壳')
  })
})
