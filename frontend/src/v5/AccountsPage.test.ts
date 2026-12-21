import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import AccountsPage from './AccountsPage.vue'
import type { Account } from './accounts'
import { usePreferences } from './preferences'

const food: Account = {
  name: 'Expenses:Food', alias: '餐饮', kind: 'expense', sort_order: 100, active: true,
  open_date: '2020-01-01', close_date: null, currencies: [], balances: {},
  credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null,
}
const card: Account = {
  ...food, name: 'Liabilities:Card', alias: '旅行卡', kind: 'credit', balances: { CNY: '-123.45' },
  credit_limit: '9007199254740993.01', credit_limit_currency: 'CNY', statement_day: 12, due_day: 29,
}
const cash: Account = { ...food, name: 'Assets:Wallet:Cash', alias: '零钱', kind: 'cash', balances: { USD: '34.56', JPY: '789' } }
const archived = { ...food, active: false, close_date: '2021-02-03' }
const list = (accounts: Account[], version = 'version-1') => Response.json({ accounts, version, currency: 'CNY' })
const completed = (_url: string, init: { headers: Record<string, string> }) =>
  Response.json({ operation_id: init.headers['X-Operation-Id'], state: 'COMPLETED' })

async function render(accounts: Account[], categories = false) {
  const fetch = vi.fn().mockResolvedValueOnce(list(accounts))
  vi.stubGlobal('fetch', fetch)
  const pinia = createPinia()
  const prefs = usePreferences(pinia)
  prefs.hidden = false
  const page = mount(AccountsPage, { props: { categories }, global: { plugins: [pinia] }, attachTo: document.body })
  await flushPromises()
  const body = (index = 1) => JSON.parse(fetch.mock.calls[index]![1].body)
  return { page, fetch, prefs, body }
}
enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

it('renders all five roots, inferred branches, original currencies and exact available credit; masks the editor too', async () => {
  const { page, prefs } = await render([cash, card, food])
  expect(page.findAll('[data-root]').map(node => node.attributes('data-root'))).toEqual(['Assets', 'Liabilities', 'Equity', 'Expenses', 'Income'])
  expect(page.get('[data-name="Assets:Wallet"]').find('.edit-row').exists()).toBe(false)
  for (const value of ['USD 34.56', 'JPY 789', 'CNY -123.45', '9007199254740993.01', '9007199254740869.56', '还款日 29 日']) {
    expect(page.text()).toContain(value)
  }
  prefs.hidden = true
  await nextTick()
  await page.get('[aria-label="编辑旅行卡"]').trigger('click')
  expect(page.get('form').text()).toContain('隐私模式')
  expect(page.text()).toContain('••••••')
  expect(page.html()).not.toMatch(/34\.56|JPY 789|123\.45|900719925474/)
  expect(page.find('input[inputmode=decimal]').exists()).toBe(false)
})

it('ignores late day results, respects server active flags, and clears stale amounts on failure', async () => {
  const { page, fetch } = await render([cash, archived])
  expect(page.text()).not.toContain('餐饮')
  let resolve!: (response: Response) => void
  fetch.mockReturnValueOnce(new Promise<Response>(done => { resolve = done }))
    .mockResolvedValueOnce(list([food])).mockResolvedValueOnce(new Response(null, { status: 503 }))
  const day = page.get('.filters input[type=date]')
  await day.setValue('2020-01-04')
  expect(page.text()).not.toContain('34.56')
  await day.setValue('2020-01-05')
  await flushPromises()
  expect(fetch).toHaveBeenLastCalledWith('/api/v1/accounts?day=2020-01-05', { cache: 'no-store' })
  resolve(list([card]))
  await flushPromises()
  expect(page.text()).toContain('餐饮')
  expect(page.text()).not.toContain('旅行卡')
  await day.setValue('2020-01-06')
  await flushPromises()
  expect(page.get('[role=alert]').text()).toContain('账本投影')
  expect(page.text()).not.toContain('餐饮')
})

it('creates an expense child from a Chinese alias, then updates its alias and order using the refreshed version', async () => {
  const { page, fetch, body } = await render([cash, food], true)
  const child = { ...food, alias: '早餐', name: 'Expenses:Food:Child' }
  fetch.mockImplementationOnce(completed).mockResolvedValueOnce(list([food, child], 'version-2'))
    .mockImplementationOnce(completed).mockResolvedValueOnce(list([food, { ...child, alias: '早饭' }], 'version-3'))
  expect(page.findAll('[data-root]')).toHaveLength(2)
  expect(page.text()).not.toContain('零钱')
  await page.get('[aria-label="在餐饮下新增子分类"]').trigger('click')
  await page.get('form input[maxlength]').setValue(' 早餐 ')
  await page.get('form input[type=date]').setValue('2026-02-01')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(body()).toEqual({ version: 'version-1', action: 'create', name: 'Expenses:Food.', day: '2026-02-01', alias: '早餐', kind: 'expense', currencies: [], sort_order: 100 })
  expect(fetch.mock.calls[1]![0]).toBe('/api/v1/accounts')
  expect(fetch.mock.calls[1]![1].headers['X-Operation-Id']).toBeTruthy()
  await page.get('[aria-label="编辑早餐"]').trigger('click')
  await page.get('form input[maxlength]').setValue('早饭')
  await page.get('form input[type=number]').setValue('12')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(body(3)).toEqual({ version: 'version-2', action: 'update', name: child.name, alias: '早饭', kind: 'expense', sort_order: 12 })
  expect(page.emitted('changed')).toHaveLength(2)
  expect(page.text()).toContain('早饭')
})

it('creates a subaccount under an implicit parent and accepts a currency list without changing the path', async () => {
  const { page, fetch, body } = await render([cash])
  fetch.mockResolvedValueOnce(Response.json({ code: 'INVALID_ACCOUNT' }, { status: 422 }))
    .mockImplementationOnce(completed).mockResolvedValueOnce(list([cash]))
  await page.get('[aria-label="在钱包下新增子账户"]').trigger('click')
  await page.get('form input[maxlength]').setValue('旅行钱包')
  expect(page.findAll('select')).toHaveLength(0)
  await page.get('[role="combobox"][aria-label="账户类型"]').trigger('click')
  await flushPromises()
  await page.findAll('[role="option"]').find(o => o.text().includes('电子钱包'))!.trigger('click')
  await flushPromises()
  const currencies = page.get('form input[placeholder^="留空不限"]')
  await currencies.setValue('abc')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(page.get('[role=alert]').text()).toContain('币种')
  expect(page.emitted('changed')).toBeUndefined()
  await currencies.setValue('usd， jpy')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(body(2)).toMatchObject({ name: 'Assets:Wallet.', alias: '旅行钱包', kind: 'wallet', currencies: ['USD', 'JPY'] })
  expect(page.emitted('changed')).toHaveLength(1)
})

it('posts unrestricted currency and exact card metadata; never computes available credit across currencies', async () => {
  const { page, fetch, body } = await render([])
  fetch.mockImplementationOnce(completed).mockResolvedValueOnce(list([{ ...card, balances: { USD: '-120' } }]))
  await page.get('[aria-label="新增负债账户"]').trigger('click')
  await page.get('form input[maxlength]').setValue('旅行卡')
  await page.get('form input[inputmode=decimal]').setValue('9007199254740993.01')
  const dates = page.findAll('form input[max="31"]')
  await dates[0]!.setValue('12')
  await dates[1]!.setValue('29')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(body()).toMatchObject({ action: 'create', name: 'Liabilities.', currencies: [], kind: 'credit',
    credit_limit: '9007199254740993.01', credit_limit_currency: 'CNY', statement_day: 12, due_day: 29 })
  expect(page.text()).toContain('待折算')
})

it('archives without deleting history and requires explicit confirmation to remove a close', async () => {
  const { page, fetch, body } = await render([food], true)
  fetch.mockImplementationOnce(completed).mockResolvedValueOnce(list([archived], 'version-2'))
    .mockImplementationOnce(completed).mockResolvedValueOnce(list([food], 'version-3'))
  await page.get('[aria-label="编辑餐饮"]').trigger('click')
  await page.get('footer button[type=button]').trigger('click')
  await page.get('form input[type=date]').setValue('2021-02-03')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(body()).toEqual({ version: 'version-1', action: 'close', name: food.name, day: '2021-02-03' })
  expect(page.text()).not.toContain('餐饮')
  await page.get('.filters input[type=checkbox]').setValue(true)
  expect(page.text()).toContain('已归档')
  await page.get('[aria-label="编辑餐饮"]').trigger('click')
  await page.get('footer button[type=button]').trigger('click')
  expect(page.get('form').text()).toContain('原停用期间也将允许记账')
  expect(page.get('button[type=submit]').attributes('disabled')).toBeDefined()
  await page.get('form').trigger('submit')
  expect(fetch).toHaveBeenCalledTimes(3)
  await page.get('form input[type=checkbox]').setValue(true)
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(body(3)).toEqual({ version: 'version-2', action: 'reopen', name: food.name, confirm_remove_close: true })
  expect(page.text()).not.toContain('已归档')
})

it('locks navigation through an unknown outcome and only checks the original operation', async () => {
  const { page, fetch } = await render([food], true)
  fetch.mockRejectedValueOnce(new Error('timeout'))
  await page.get('[aria-label="编辑餐饮"]').trigger('click')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(page.emitted('lock')).toEqual([[true]])
  expect(page.get('fieldset').attributes('disabled')).toBeDefined()
  expect(page.get('[aria-label="取消"]').attributes('disabled')).toBeDefined()
  await page.get('form').trigger('submit')
  expect(fetch).toHaveBeenCalledTimes(2)
  const id = fetch.mock.calls[1]![1].headers['X-Operation-Id']
  fetch.mockResolvedValueOnce(Response.json({ operation_id: id, state: 'COMPLETED' })).mockResolvedValueOnce(list([food]))
  await page.get('[role=alert] button').trigger('click')
  await flushPromises()
  expect(fetch.mock.calls[2]).toEqual([`/api/v1/system/operations/${id}`, { cache: 'no-store' }])
  expect(page.emitted('lock')).toEqual([[true], [false]])
  expect(page.emitted('changed')).toHaveLength(1)
})

it('does not retry or overwrite after a version conflict', async () => {
  const { page, fetch } = await render([cash])
  fetch.mockResolvedValueOnce(Response.json({ code: 'LEDGER_WRITE_CONFLICT' }, { status: 409 }))
    .mockResolvedValueOnce(list([{ ...cash, alias: '新名称' }], 'latest'))
  await page.get('[aria-label="编辑零钱"]').trigger('click')
  await page.get('form').trigger('submit')
  await flushPromises()
  expect(page.get('[role=alert]').text()).toContain('其他页面修改')
  await page.get('form').trigger('submit')
  expect(fetch).toHaveBeenCalledTimes(2)
  await page.get('[role=alert] button').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('新名称')
  expect(page.emitted('changed')).toBeUndefined()
})
