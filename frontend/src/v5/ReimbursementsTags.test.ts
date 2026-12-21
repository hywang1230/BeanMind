import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ReimbursementsPage from './ReimbursementsPage.vue'
import TagsProjectsPage from './TagsProjectsPage.vue'
import { usePreferences } from './preferences'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('ReimbursementsPage', () => {
  it('displays dynamic reimbursement statuses and submits partial recovery + personal absorb', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/reimbursements') {
        return Response.json({
          operating_currency: 'CNY',
          open_totals: { CNY: '400' },
          items: [
            {
              link: 'reimb-202612-001', advance_tx_id: 'tx-1', tx_date: '2026-12-01',
              payee: '携程', narration: '出差机票', receivable_account: 'Assets:Receivables:Company',
              receivable_alias: '公司报销', currency: 'CNY', original_amount: '1000',
              recovered_amount: '600', absorbed_amount: '0', remaining_amount: '400',
              status: 'partial', settlements: [],
            },
          ],
        })
      }
      if (url === '/api/v1/accounts') {
        return Response.json({
          version: 'v1', currency: 'CNY',
          accounts: [
            { name: 'Assets:Bank:Savings', alias: '工资卡', kind: 'bank', sort_order: 1, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
            { name: 'Expenses:Food', alias: '餐饮', kind: 'expense', sort_order: 2, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
          ],
        })
      }
      if (url === '/api/v1/reimbursements/settle' && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'reimb_settle', state: 'COMPLETED', result_id: 'tx-s2', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(ReimbursementsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()
    expect(page.text()).toContain('部分收回')
    expect(page.text()).toContain('CNY 400.00')

    await page.get('button[aria-label="核销携程"]').trigger('click')
    await flushPromises()
    expect(document.body.querySelectorAll('select')).toHaveLength(0)
    expect(document.body.querySelector('[role="combobox"][aria-label="核销收款账户"]')?.textContent).toContain('工资卡')
    expect(document.body.querySelector('[role="combobox"][aria-label="个人支出科目"]')?.textContent).toContain('餐饮')
    const recInput = document.body.querySelector('input[aria-label="回款金额"]') as HTMLInputElement
    recInput.value = '200'
    recInput.dispatchEvent(new Event('input'))
    const absInput = document.body.querySelector('input[aria-label="转个人金额"]') as HTMLInputElement
    absInput.value = '200'
    absInput.dispatchEvent(new Event('input'))
    await flushPromises()
    const btn = [...document.body.querySelectorAll('button')].find(b => b.textContent === '确认核销') as HTMLButtonElement
    btn.click()
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/reimbursements/settle')
    expect(JSON.parse(postCall![1].body)).toMatchObject({
      link: 'reimb-202612-001',
      recovered_amount: '200',
      absorbed_amount: '200',
    })
  })

  it('records an advance through AppleSelect pickers with friendly account labels', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/reimbursements') {
        return Response.json({ operating_currency: 'CNY', open_totals: {}, items: [] })
      }
      if (url === '/api/v1/accounts') {
        return Response.json({
          version: 'v1', currency: 'CNY',
          accounts: [
            { name: 'Assets:Receivables:Company', alias: '公司报销', kind: 'receivable', sort_order: 1, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
            { name: 'Assets:Bank:Savings', alias: '工资卡', kind: 'bank', sort_order: 2, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
          ],
        })
      }
      if (url === '/api/v1/reimbursements/advance' && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'reimb_advance', state: 'COMPLETED', result_id: 'tx-a1', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(ReimbursementsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()

    await page.findAll('button').find(b => b.text().includes('记录垫付 / AA'))!.trigger('click')
    await flushPromises()
    expect(document.body.querySelectorAll('select')).toHaveLength(0)
    const receivable = document.body.querySelector('[role="combobox"][aria-label="应收科目"]') as HTMLButtonElement
    expect(receivable.textContent).toContain('公司报销')
    receivable.click()
    await flushPromises()
    const receivableOptions = [...document.body.querySelectorAll('[role="option"]')].map(o => o.textContent ?? '')
    expect(receivableOptions.some(text => text.includes('公司报销') && text.includes('应收待报销'))).toBe(true)
    const companyOption = [...document.body.querySelectorAll('[role="option"]')].find(o => o.textContent?.includes('公司报销')) as HTMLElement
    companyOption.click()
    await flushPromises()

    const amount = document.body.querySelector('input[aria-label="待报销金额"]') as HTMLInputElement
    amount.value = '1000'
    amount.dispatchEvent(new Event('input'))
    await flushPromises()
    const saveBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent === '保存垫付记录') as HTMLButtonElement
    saveBtn.click()
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/reimbursements/advance')
    expect(JSON.parse(postCall![1].body)).toMatchObject({
      receivable_account: 'Assets:Receivables:Company',
      funding_account: 'Assets:Bank:Savings',
      reimbursable_amount: '1000',
    })
  })
})

describe('TagsProjectsPage', () => {
  it('creates Chinese display name mapped to ASCII slug and renders timeline', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/tags' && !init?.method) {
        return Response.json({
          operating_currency: 'CNY',
          items: [{ kind: 'tag', slug: 'tag-1234abcd', display_name: '出差', color: null, tx_count: 2, expenses: '500', income: '0', net: '-500' }],
        })
      }
      if (url === '/api/v1/tags' && init?.method === 'POST') {
        return Response.json({ kind: 'tag', slug: 'tag-9999eeee', display_name: '团建', color: null })
      }
      if (url.includes('/summary')) {
        return Response.json({
          kind: 'tag', slug: 'tag-1234abcd', display_name: '出差', operating_currency: 'CNY',
          tx_count: 2, expenses: '500', income: '0', net: '-500', transactions: [],
        })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const page = mount(TagsProjectsPage, { global: { plugins: [pinia] }, attachTo: document.body })
    await flushPromises()
    expect(page.text()).toContain('出差')
    expect(page.text()).toContain('#tag-1234abcd')

    await page.get('input[aria-label="显示名称"]').setValue('团建')
    await page.get('form.create-form').trigger('submit')
    await flushPromises()
    expect(page.text()).toContain('#tag-9999eeee')
  })
})
