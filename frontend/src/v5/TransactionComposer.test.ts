import { createPinia } from 'pinia'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TransactionComposer from './TransactionComposer.vue'
import type { Account } from './accounts'
import { usePreferences } from './preferences'
import {
  buildSplitPostings,
  buildTransferPostings,
  impliedRate,
  type Suggestions,
  type TemplateRecord,
} from './transactions'

const bank: Account = {
  name: 'Assets:Bank:Savings', alias: '工资卡', kind: 'bank', sort_order: 10, active: true,
  open_date: '2020-01-01', close_date: null, currencies: [], balances: { CNY: '5000' },
  credit_limit: null, credit_limit_currency: null, statement_day: null, due_day: null,
}
const usdBank: Account = {
  ...bank, name: 'Assets:Bank:USD', alias: '美元卡', currencies: ['USD'], balances: { USD: '100' },
}
const food: Account = {
  ...bank, name: 'Expenses:Food', alias: '餐饮', kind: 'expense', balances: {},
}
const transport: Account = {
  ...bank, name: 'Expenses:Transport', alias: '交通', kind: 'expense', balances: {},
}
const wireFee: Account = {
  ...bank, name: 'Expenses:Fees:Wire', alias: '汇款费', kind: 'expense', currencies: ['CNY'], balances: {},
}
const usdFee: Account = {
  ...bank, name: 'Expenses:Fees:USDOnly', alias: '美元费', kind: 'expense', currencies: ['USD'], balances: {},
}
const salary: Account = {
  ...bank, name: 'Income:Salary', alias: '工资', kind: 'income', balances: {},
}

const sampleSuggestions: Suggestions = {
  operating_currency: 'CNY',
  commodities: [{ code: 'CNY', precision: 2 }, { code: 'USD', precision: 2 }],
  recent_accounts: {
    expense: { categories: ['Expenses:Food', 'Expenses:Transport'], funding: ['Assets:Bank:Savings'] },
    income: { categories: ['Income:Salary'], funding: ['Assets:Bank:Savings'] },
    transfer: { from: ['Assets:Bank:Savings'], to: ['Assets:Bank:USD'] },
  },
  recent_payees: [
    {
      payee: '星巴克', count: 5, last_date: '2026-12-10', last_tx_kind: 'expense',
      last_category: 'Expenses:Food', last_account: 'Assets:Bank:Savings',
      last_currency: 'CNY', last_narration: '拿铁',
    },
  ],
}

const coffeeTpl: TemplateRecord = {
  id: 'tpl-1', name: '早安咖啡', icon: '☕', tx_kind: 'expense',
  payload: { category: 'Expenses:Food', account: 'Assets:Bank:Savings', amount: '32.00', currency: 'CNY', payee: '星巴克', narration: '美式' },
  is_pinned: true, use_count: 2, sort_order: 1, created_at: '2026-12-01T00:00:00Z',
}

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('v5 transaction helpers', () => {
  it('computes exact implied rate and cross-currency @@ postings with separate fee', () => {
    expect(impliedRate('720', '100')).toBe('7.2')
    expect(impliedRate('20', '3')).toBe('6.666667')
    const built = buildTransferPostings({
      fromAccount: 'Assets:Bank:Savings',
      toAccount: 'Assets:Bank:USD',
      sourceAmount: '720',
      sourceCurrency: 'CNY',
      sourcePrecision: 2,
      targetAmount: '100',
      targetCurrency: 'USD',
      targetPrecision: 2,
      feeAmount: '15.5',
      feeAccount: 'Expenses:Fees:Wire',
    })
    expect(built).toEqual({
      totalDebit: '735.50',
      postings: [
        { account: 'Assets:Bank:USD', amount: '100.00', currency: 'USD', total_price: '720.00', price_currency: 'CNY' },
        { account: 'Expenses:Fees:Wire', amount: '15.50', currency: 'CNY' },
        { account: 'Assets:Bank:Savings', amount: '-735.50', currency: 'CNY' },
      ],
    })
  })

  it('builds balanced split postings', () => {
    const postings = buildSplitPostings(
      'expense',
      'Assets:Bank:Savings',
      [{ account: 'Expenses:Food', amount: '12.3' }, { account: 'Expenses:Transport', amount: '7.7' }],
      'CNY',
      2,
    )
    expect(postings).toEqual([
      { account: 'Expenses:Food', amount: '12.30', currency: 'CNY' },
      { account: 'Expenses:Transport', amount: '7.70', currency: 'CNY' },
      { account: 'Assets:Bank:Savings', amount: '-20.00', currency: 'CNY' },
    ])
  })
})

describe('TransactionComposer', () => {
  async function mountComposer(templates: TemplateRecord[] = [coffeeTpl], preset: TemplateRecord | null = null) {
    const fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/transactions/suggestions')) return Response.json(sampleSuggestions)
      if (url.startsWith('/api/v1/accounts')) {
        return Response.json({ version: 'v1', currency: 'CNY', accounts: [bank, usdBank, food, transport, wireFee, usdFee, salary] })
      }
      if (url === '/api/v1/transactions' && init?.method === 'POST') {
        const op = (init.headers as Record<string, string>)['X-Operation-Id']
        return Response.json({ operation_id: op, op_type: 'tx_create', state: 'COMPLETED', result_id: 'tx-1', error_code: null })
      }
      return Response.json({})
    })
    vi.stubGlobal('fetch', fetch)
    const pinia = createPinia()
    usePreferences(pinia).hidden = false
    const wrapper = mount(TransactionComposer, {
      props: { open: false, preset, templates },
      global: { plugins: [pinia] },
      attachTo: document.body,
    })
    await wrapper.setProps({ open: true })
    await flushPromises()
    return { wrapper, fetch }
  }

  it('rejects negative zero and flips the entire expression for signed expenses', async () => {
    const { fetch } = await mountComposer()
    const form = document.body.querySelector<HTMLFormElement>('form.composer-form')!
    const input = form.querySelector<HTMLInputElement>('[aria-label="金额"]')!
    const toggle = form.querySelector<HTMLButtonElement>('[aria-label="切换正负号"]')!
    input.value = '-0.00'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    expect(toggle.parentElement!.querySelector('button.submit')!.hasAttribute('disabled')).toBe(true)
    input.value = '10+2.34'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    toggle.click()
    await flushPromises()
    expect(input.value).toBe('-10-2.34')
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await flushPromises()
    const call = fetch.mock.calls.find(c => c[0] === '/api/v1/transactions')!
    expect(JSON.parse(call[1].body)).toMatchObject({ tx_kind: 'expense', amount: '-12.34' })
  })

  it('evaluates amount expressions and submits simple expense with X-Operation-Id', async () => {
    const { wrapper, fetch } = await mountComposer()
    const amountInput = document.body.querySelector('input[aria-label="金额"]') as HTMLInputElement
    amountInput.value = '12.5+8'
    amountInput.dispatchEvent(new Event('input'))
    await flushPromises()
    expect(document.body.textContent).toContain('= 20.50 CNY')

    const form = document.body.querySelector('form.composer-form') as HTMLFormElement
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await flushPromises()

    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/transactions')
    expect(postCall).toBeTruthy()
    const accountsCall = fetch.mock.calls.find(c => String(c[0]).startsWith('/api/v1/accounts'))
    expect(String(accountsCall?.[0])).toContain('include_balances=false')
    expect(JSON.parse(postCall![1].body)).toMatchObject({
      tx_kind: 'expense',
      debit: 'Expenses:Food',
      credit: 'Assets:Bank:Savings',
      amount: '20.50',
      currency: 'CNY',
    })
    expect(wrapper.emitted('saved')).toEqual([['tx-1']])
  })

  it('stays open after saving a preset and starts a fresh transaction with a new operation id', async () => {
    const { wrapper, fetch } = await mountComposer([coffeeTpl], coffeeTpl)
    const form = document.querySelector<HTMLFormElement>('.composer-form')!
    const amount = form.querySelector<HTMLInputElement>('[aria-label="金额"]')!
    const scroll = form.querySelector<HTMLElement>('.composer-scroll')!
    scroll.scrollTop = 100
    form.requestSubmit()
    await flushPromises()

    expect(wrapper.emitted('update:open')).toBeUndefined()
    expect(wrapper.emitted('templateUsed')).toHaveLength(1)
    expect(scroll.scrollTop).toBe(0)
    expect(document.activeElement).toBe(amount)
    expect(amount.value).toBe('')
    expect(form.querySelector<HTMLInputElement>('[aria-label="备注"]')!.value).toBe('')
    expect(form.querySelector('.chip.picked')).toBeNull()
    expect(form.querySelector('.more-panel')).toBeNull()
    expect(form.querySelector<HTMLButtonElement>('.submit-btn')!.disabled).toBe(true)
    expect(form.textContent).toContain('已保存，可继续记账')

    amount.value = '10'
    amount.dispatchEvent(new Event('input'))
    await flushPromises()
    expect(form.textContent).not.toContain('已保存，可继续记账')
    form.requestSubmit()
    await flushPromises()
    const posts = fetch.mock.calls.filter(c => c[0] === '/api/v1/transactions')
    expect(posts).toHaveLength(2)
    expect(posts[1]![1].headers['X-Operation-Id']).not.toBe(posts[0]![1].headers['X-Operation-Id'])
    const payload = JSON.parse(posts[1]![1].body)
    expect(payload).toMatchObject({ amount: '10.00', narration: '', tx_kind: 'expense' })
    expect(payload).not.toHaveProperty('template_id')
    expect(payload).not.toHaveProperty('payee')
    expect(wrapper.emitted('templateUsed')).toHaveLength(1)
    expect(wrapper.emitted('saved')).toHaveLength(2)
    document.querySelector<HTMLButtonElement>('[aria-label="关闭记账"]')!.click()
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('keeps the draft on a failed save', async () => {
    const { wrapper, fetch } = await mountComposer([coffeeTpl], coffeeTpl)
    fetch.mockResolvedValueOnce(Response.json({ code: 'INVALID_AMOUNT' }, { status: 422 }))
    document.querySelector<HTMLFormElement>('.composer-form')!.requestSubmit()
    await flushPromises()
    expect(document.body.textContent).toContain('未保存交易')
    expect(document.querySelector<HTMLInputElement>('[aria-label="金额"]')!.value).toBe('32.00')
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })

  it('applies template, expands cross-currency @@ with eligible fee accounts only, and supports split', async () => {
    const { fetch } = await mountComposer([coffeeTpl], coffeeTpl)
    const amountInput = document.body.querySelector('input[aria-label="金额"]') as HTMLInputElement
    expect(amountInput.value).toBe('32.00')
    expect(document.body.querySelectorAll('select')).toHaveLength(0)

    const openOptions = async (label: string) => {
      const trigger = document.body.querySelector(`[role="combobox"][aria-label="${label}"]`) as HTMLButtonElement
      trigger.click()
      await flushPromises()
      return [...document.body.querySelectorAll('[role="option"]')].map(o => ({
        label: o.querySelector('strong')?.textContent ?? '',
        hint: o.querySelector('small')?.textContent ?? '',
      }))
    }
    const closePicker = async (label: string) => {
      const trigger = document.body.querySelector(`[role="combobox"][aria-label="${label}"]`) as HTMLButtonElement
      trigger.click()
      await flushPromises()
    }

    const categoryOptions = await openOptions('分类')
    expect(categoryOptions).toContainEqual({ label: '餐饮', hint: '支出 · Food' })
    await closePicker('分类')
    const fundingOptions = await openOptions('资金账户')
    expect(fundingOptions).toContainEqual({ label: '工资卡', hint: '银行存款 · Savings' })
    await closePicker('资金账户')
    expect((document.body.querySelector('[role="combobox"][aria-label="资金账户"]')?.textContent) ?? '').toContain('工资卡')

    // Switch to transfer mode -> auto-detects CNY -> USD cross currency
    const transferTab = [...document.body.querySelectorAll('[role="tab"]')].find(b => b.textContent === '转账') as HTMLButtonElement
    transferTab.click()
    await flushPromises()

    const feeOptions = await openOptions('手续费科目')
    expect(feeOptions).toContainEqual({ label: '汇款费', hint: '支出 · Fees · Wire' })
    expect(feeOptions).not.toContainEqual({ label: '美元费', hint: '支出 · Fees · USDOnly' })
    await closePicker('手续费科目')

    const srcAmt = document.body.querySelector('input[aria-label="金额"]') as HTMLInputElement
    srcAmt.value = '720'
    srcAmt.dispatchEvent(new Event('input'))
    const dstAmt = document.body.querySelector('input[aria-label="转入金额"]') as HTMLInputElement
    dstAmt.value = '100'
    dstAmt.dispatchEvent(new Event('input'))
    const feeAmt = document.body.querySelector('input[aria-label="手续费金额"]') as HTMLInputElement
    feeAmt.value = '15'
    feeAmt.dispatchEvent(new Event('input'))
    await openOptions('手续费科目')
    const wireOption = [...document.body.querySelectorAll('[role="option"]')]
      .find(o => o.querySelector('strong')?.textContent === '汇款费') as HTMLElement
    wireOption.click()
    await flushPromises()

    expect(document.body.textContent).toContain('隐含汇率：1 USD ≈ 7.2 CNY')
    expect(document.body.textContent).toContain('735.00 CNY')

    const form = document.body.querySelector('form.composer-form') as HTMLFormElement
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await flushPromises()
    const postCall = fetch.mock.calls.find(c => c[0] === '/api/v1/transactions')
    expect(JSON.parse(postCall![1].body).postings).toEqual([
      { account: 'Assets:Bank:USD', amount: '100.00', currency: 'USD', total_price: '720.00', price_currency: 'CNY' },
      { account: 'Expenses:Fees:Wire', amount: '15.00', currency: 'CNY' },
      { account: 'Assets:Bank:Savings', amount: '-735.00', currency: 'CNY' },
    ])
  })

  it('locks form on unconfirmed write and only checks GET operation status without re-posting', async () => {
    const { wrapper, fetch } = await mountComposer()
    let capturedOp = ''
    fetch.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/transactions' && init?.method === 'POST') {
        capturedOp = (init.headers as Record<string, string>)['X-Operation-Id']!
        throw new Error('network lost')
      }
      if (url === `/api/v1/system/operations/${capturedOp}`) {
        return Response.json({ operation_id: capturedOp, op_type: 'tx_create', state: 'COMPLETED', result_id: 'tx-recovered', error_code: null })
      }
      return Response.json({})
    })

    const amountInput = document.body.querySelector('input[aria-label="金额"]') as HTMLInputElement
    amountInput.value = '45'
    amountInput.dispatchEvent(new Event('input'))
    await flushPromises()

    const form = document.body.querySelector('form.composer-form') as HTMLFormElement
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await flushPromises()

    expect(wrapper.emitted('lock')).toContainEqual([true])
    expect(document.body.textContent).toContain('提交结果未确认，请勿重复提交')

    // Submitting again while unconfirmed does NOT fire another POST
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await flushPromises()
    expect(fetch.mock.calls.filter(c => c[0] === '/api/v1/transactions')).toHaveLength(1)

    const checkBtn = [...document.body.querySelectorAll('button')].find(b => b.textContent === '核对提交结果') as HTMLButtonElement
    checkBtn.click()
    await flushPromises()

    expect(fetch.mock.calls.filter(c => c[0] === '/api/v1/transactions')).toHaveLength(1)
    expect(fetch.mock.calls.some(c => c[0] === `/api/v1/system/operations/${capturedOp}`)).toBe(true)
    expect(wrapper.emitted('lock')).toContainEqual([false])
    expect(wrapper.emitted('saved')).toEqual([['tx-recovered']])
    expect(wrapper.emitted('update:open')).toBeUndefined()
    expect(amountInput.value).toBe('')
  })
  it('uses dedicated transfer layout with primary amount/date row, account cards, and full-width more toggle', async () => {
    await mountComposer()
    const transferTab = [...document.body.querySelectorAll('[role="tab"]')].find(b => b.textContent === '转账') as HTMLButtonElement
    transferTab.click()
    await flushPromises()

    const form = document.body.querySelector('form.composer-form') as HTMLFormElement
    expect(form.classList.contains('composer-form-transfer')).toBe(true)
    expect(document.body.querySelector('.row-2')).toBeNull()

    const primary = document.body.querySelector('.transfer-primary') as HTMLElement
    expect(primary).toBeTruthy()
    expect(primary.querySelector('input[aria-label="金额"]')).toBeTruthy()
    expect(primary.querySelector('input[aria-label="记账日期"]')).toBeTruthy()

    const layout = document.body.querySelector('.transfer-layout') as HTMLElement
    expect(layout).toBeTruthy()
    expect(layout.querySelector('input[aria-label="金额"]')).toBeNull()
    expect(layout.querySelector('input[aria-label="记账日期"]')).toBeNull()
    const cards = [...layout.querySelectorAll('.transfer-account-card')]
    expect(cards).toHaveLength(2)
    expect(cards[0]!.textContent).toContain('转出账户')
    expect(cards[0]!.textContent).toContain('转出币种')
    expect(cards[1]!.textContent).toContain('转入账户')
    expect(cards[1]!.textContent).toContain('转入币种')
    expect(cards[0]!.querySelector('.transfer-field [role="combobox"][aria-label="转出账户"]')).toBeTruthy()
    expect(cards[0]!.querySelector('.transfer-currency-row [role="combobox"][aria-label="转出币种"]')).toBeTruthy()
    expect(cards[1]!.querySelector('.transfer-field [role="combobox"][aria-label="转入账户"]')).toBeTruthy()
    expect(cards[1]!.querySelector('.transfer-currency-row [role="combobox"][aria-label="转入币种"]')).toBeTruthy()
    expect(document.body.querySelectorAll('select')).toHaveLength(0)

    const more = document.body.querySelector('button.more-toggle') as HTMLButtonElement
    expect(more).toBeTruthy()
    expect(more.getAttribute('aria-expanded')).toBe('false')
    expect(more.textContent).toContain('更多选项')
    more.click()
    await flushPromises()
    expect(more.getAttribute('aria-expanded')).toBe('true')
    expect(document.body.querySelector('.more-panel .composer-grid-2.single')).toBeTruthy()

    const expenseTab = [...document.body.querySelectorAll('[role="tab"]')].find(b => b.textContent === '支出') as HTMLButtonElement
    expenseTab.click()
    await flushPromises()
    expect(document.body.querySelector('.transfer-layout')).toBeNull()
    expect(document.body.querySelector('.composer-form-transfer')).toBeNull()
  })

  it('allows collapsing the mobile keypad and renders a full-width date field wrapper', async () => {
    await mountComposer()
    const keypadWrap = document.body.querySelector('.keypad-wrap') as HTMLElement
    const foot = document.body.querySelector('.composer-foot') as HTMLElement
    expect(keypadWrap.classList.contains('mobile-sticky')).toBe(true)
    expect(foot.classList.contains('mobile-hide')).toBe(true)

    const collapseBtn = document.body.querySelector('button.keypad-collapse-btn') as HTMLButtonElement
    expect(collapseBtn).toBeTruthy()
    collapseBtn.click()
    await flushPromises()
    expect(keypadWrap.classList.contains('mobile-sticky')).toBe(false)
    expect(foot.classList.contains('mobile-hide')).toBe(false)

    const dateField = document.body.querySelector('.date-field') as HTMLElement
    expect(dateField).toBeTruthy()
    expect(dateField.querySelector('input[type="date"][aria-label="记账日期"]')).toBeTruthy()
    expect(dateField.querySelector('.date-display')?.textContent?.trim()).toMatch(/^\d{4}-\d{2}-\d{2}$/)
  })

  function useMobileViewport() {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true,
      media: '(max-width: 767px)',
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })))
  }

  it('selects mobile shortcuts and collapses the keypad in one tap without moving buttons on press', async () => {
    useMobileViewport()
    await mountComposer()
    const keypad = document.querySelector('.keypad-wrap')!
    const amount = document.querySelector<HTMLInputElement>('[aria-label="金额"]')!
    for (const group of ['常用分类', '常用账户']) {
      amount.click()
      await flushPromises()
      const button = document.querySelector<HTMLButtonElement>(`[aria-label="${group}"] .pill:not(.picked)`)!
      button.dispatchEvent(new Event('pointerdown', { bubbles: true }))
      button.focus()
      await flushPromises()
      expect(keypad.classList.contains('mobile-sticky')).toBe(true)
      expect(button.classList.contains('picked')).toBe(false)
      button.click()
      await flushPromises()
      expect(button.classList.contains('picked')).toBe(true)
      expect(keypad.classList.contains('mobile-sticky')).toBe(false)
    }
  })

  it('uses custom keypad instead of system keyboard on mobile and auto-collapses when leaving amount area', async () => {
    useMobileViewport()
    await mountComposer()

    const amountInput = document.body.querySelector('input[aria-label="金额"]') as HTMLInputElement
    const amountBox = document.body.querySelector('.amount-box') as HTMLElement
    const keypadWrap = document.body.querySelector('.keypad-wrap') as HTMLElement

    expect(amountInput.getAttribute('inputmode')).toBe('none')
    expect(amountInput.readOnly).toBe(true)
    expect(keypadWrap.classList.contains('mobile-sticky')).toBe(true)
    expect(amountBox.classList.contains('keypad-active')).toBe(true)

    const narrationInput = document.body.querySelector('input[aria-label="备注"]') as HTMLInputElement
    narrationInput.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await flushPromises()
    expect(keypadWrap.classList.contains('mobile-sticky')).toBe(false)
    expect(amountBox.classList.contains('keypad-active')).toBe(false)

    amountBox.click()
    await flushPromises()
    expect(keypadWrap.classList.contains('mobile-sticky')).toBe(true)
    expect(amountBox.classList.contains('keypad-active')).toBe(true)
  })
})
