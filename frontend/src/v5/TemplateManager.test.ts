import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TemplateManager from './TemplateManager.vue'

const accounts = [
  { name: 'Assets:Bank:Savings', alias: '工资卡', kind: 'bank', sort_order: 1, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
  { name: 'Assets:WeChat', alias: '微信零钱', kind: 'wallet', sort_order: 2, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
  { name: 'Expenses:Food', alias: '餐饮', kind: 'expense', sort_order: 3, active: true, open_date: '2020-01-01', close_date: null, currencies: [], balances: {}, credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null },
]

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('TemplateManager', () => {
  it('edits templates through AppleSelect with friendly account hints and transfer semantics', async () => {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/accounts') return Response.json({ version: 'v1', currency: 'CNY', accounts })
      if (url === '/api/v1/templates' && init?.method === 'POST') return Response.json({ id: 'tpl-1' })
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const page = mount(TemplateManager, { props: { open: false, templates: [] }, attachTo: document.body })
    await page.setProps({ open: true })
    await flushPromises()

    expect(page.findAll('select')).toHaveLength(0)

    await page.get('[role="combobox"][aria-label="分类"]').trigger('click')
    await flushPromises()
    const categoryOptions = page.findAll('[role="option"]').map(o => ({
      label: o.get('strong').text(),
      hint: o.find('small').exists() ? o.find('small').text() : '',
    }))
    expect(categoryOptions[0]).toEqual({ label: '不预设', hint: '' })
    expect(categoryOptions).toContainEqual({ label: '餐饮', hint: '支出 · Food' })
    await page.findAll('[role="option"]').find(o => o.get('strong').text() === '餐饮')!.trigger('click')
    await flushPromises()

    await page.get('[role="combobox"][aria-label="模板类型"]').trigger('click')
    await flushPromises()
    await page.findAll('[role="option"]').find(o => o.get('strong').text() === '转账')!.trigger('click')
    await flushPromises()
    expect(page.get('[role="combobox"][aria-label="转入账户"]').text()).toContain('不预设')
    expect(page.get('[role="combobox"][aria-label="资金账户"]').text()).toContain('不预设')

    await page.get('[role="combobox"][aria-label="资金账户"]').trigger('click')
    await flushPromises()
    const fundingOptions = page.findAll('[role="option"]').map(o => ({
      label: o.get('strong').text(),
      hint: o.find('small').exists() ? o.find('small').text() : '',
    }))
    expect(fundingOptions).toContainEqual({ label: '工资卡', hint: '银行存款 · Savings' })
    await page.findAll('[role="option"]').find(o => o.get('strong').text() === '工资卡')!.trigger('click')
    await flushPromises()

    await page.get('[role="combobox"][aria-label="转入账户"]').trigger('click')
    await flushPromises()
    await page.findAll('[role="option"]').find(o => o.get('strong').text() === '微信零钱')!.trigger('click')
    await flushPromises()

    await page.get('input[placeholder^="如：咖啡"]').setValue('通勤转账')
    await page.get('form.editor').trigger('submit')
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/templates' && c[1]?.method === 'POST')
    expect(JSON.parse(postCall![1].body)).toMatchObject({
      name: '通勤转账',
      tx_kind: 'transfer',
      payload: { account: 'Assets:Bank:Savings', to_account: 'Assets:WeChat', currency: 'CNY' },
    })
  })
})
