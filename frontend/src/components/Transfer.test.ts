import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import Vant from 'vant'
import { describe, expect, it, vi } from 'vitest'
import { draftFromTransaction, toCreateRequest, useTransactionDraftStore } from '../stores/transactionDraft'
import { debit, exchangeRate } from '../utils/transfer'
import TransactionForm from './TransactionForm.vue'
import TransactionPostings from './TransactionPostings.vue'
import AccountPicker from './AccountPicker.vue'
import MoneyInput from './MoneyInput.vue'
import SelectPickerField from './SelectPickerField.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('../api/accounts', () => ({ accountsApi: { getAccounts: async () => [
  { name: 'Assets:Bank', currencies: ['CNY'] },
  { name: 'Assets:Foreign', currencies: ['USD', 'EUR'] },
  { name: 'Assets:Wallet', currencies: [] },
  { name: 'Expenses:Fee', currencies: ['CNY'] },
] } }))
vi.mock('../api/transactions', () => ({ transactionsApi: { getPayees: async () => [] } }))
vi.mock('../api/currencies', () => ({ currenciesApi: { listEnabledCodes: async () => ['CNY', 'USD'] } }))

const postings = [
  { account: 'Assets:Bank', currency: 'CNY', amount: '-727.00' },
  { account: 'Assets:Foreign', currency: 'USD', amount: '100.00', total_price: '725.00', price_currency: 'CNY' },
  { account: 'Expenses:Fee', currency: 'CNY', amount: '2.00' },
]
const transaction = { id: 'fx', date: '2026-01-01', transaction_type: 'expense' as const, postings, display_amounts: [] }

async function createTransfer(target: string) {
  const global = { plugins: [Vant, createPinia()] }
  const wrapper = mount(TransactionForm, { global })
  await flushPromises()
  await wrapper.findAll('.van-radio')[2]!.trigger('click')
  const accounts = wrapper.findAllComponents(AccountPicker)
  accounts[0]!.vm.$emit('update:modelValue', 'Assets:Bank')
  accounts[1]!.vm.$emit('update:modelValue', target)
  await flushPromises()
  return { wrapper, global }
}

describe('cross-currency transfers', () => {
  it('expands automatically, validates fee account, saves and restores the exact request', async () => {
    const { wrapper, global } = await createTransfer('Assets:Foreign')
    const fields = wrapper.findAllComponents(MoneyInput)
    expect(fields.map(field => field.props('currency'))).toEqual(['CNY', 'USD', 'CNY'])
    fields[0]!.vm.$emit('update:modelValue', '725')
    fields[1]!.vm.$emit('update:modelValue', '100')
    fields[2]!.vm.$emit('update:modelValue', '2')
    await flushPromises()
    expect(wrapper.text()).toContain('1 USD = 7.2500 CNY')
    expect(wrapper.text()).toContain('合计扣款727.00 CNY')
    const fee = wrapper.findAllComponents(AccountPicker)[2]!
    const save = wrapper.find('.transaction-submit button')
    for (const name of ['', 'Expenses:Missing', 'Assets:Bank']) {
      fee.vm.$emit('update:modelValue', name)
      await save.trigger('click')
      expect(wrapper.emitted('submit')).toBeUndefined()
    }
    fee.vm.$emit('update:modelValue', 'Expenses:Fee')
    await save.trigger('click')
    expect(wrapper.emitted('submit')?.[0]?.[0]).toMatchObject({ postings })
    expect(useTransactionDraftStore().draft?.exchange?.fee).toBe('2')
    wrapper.unmount()
    const restored = mount(TransactionForm, { global })
    await flushPromises()
    expect(restored.text()).toContain('727.00 CNY')
    await restored.find('.transaction-submit button').trigger('click')
    expect(restored.emitted('submit')?.[0]?.[0]).toMatchObject({ postings })
  })

  it('defaults to a common currency, allows switching and removes stale fees', async () => {
    const { wrapper } = await createTransfer('Assets:Wallet')
    const selector = wrapper.findAllComponents(SelectPickerField)[1]!
    expect(wrapper.findAllComponents(MoneyInput)).toHaveLength(1)
    selector.vm.$emit('update:modelValue', 'USD')
    await flushPromises()
    const fields = wrapper.findAllComponents(MoneyInput)
    fields[0]!.vm.$emit('update:modelValue', '725')
    fields[1]!.vm.$emit('update:modelValue', '100')
    fields[2]!.vm.$emit('update:modelValue', '0')
    await wrapper.find('.transaction-submit button').trigger('click')
    expect(wrapper.emitted('submit')?.[0]?.[0]).toMatchObject({ postings: [
      { ...postings[0], amount: '-725.00' }, { ...postings[1], account: 'Assets:Wallet' },
    ] })
    fields[2]!.vm.$emit('update:modelValue', '2')
    selector.vm.$emit('update:modelValue', 'CNY')
    await flushPromises()
    expect(wrapper.findAllComponents(MoneyInput)).toHaveLength(1)
    await wrapper.find('.transaction-submit button').trigger('click')
    expect(wrapper.emitted('submit')?.[1]?.[0]).toEqual(expect.objectContaining({ postings: [
      { ...postings[0], amount: '-725.00' }, { account: 'Assets:Wallet', amount: '725.00', currency: 'CNY' },
    ] }))
  })

  it('recognizes reordered fee postings before expense inference and shows the price', async () => {
    const initial = { ...transaction, postings: [...postings].reverse() }
    const wrapper = mount(TransactionForm, { props: { initial, mode: 'edit' }, global: { plugins: [Vant, createPinia()] } })
    await flushPromises()
    expect(wrapper.findComponent(MoneyInput).props('modelValue')).toBe('725.00')
    await wrapper.find('.transaction-submit button').trigger('click')
    expect(wrapper.emitted('submit')?.[0]?.[0]).toMatchObject({ postings })
    const details = mount(TransactionPostings, { props: { postings }, global: { plugins: [Vant] } })
    expect(details.text()).toContain('总价 725.00 CNY')
    expect(details.text()).toContain('1 USD = 7.2500 CNY')
  })

  it('restores unsaved exchange inputs and rejects negative fees and zero amounts', async () => {
    const { wrapper, global } = await createTransfer('Assets:Foreign')
    const fields = wrapper.findAllComponents(MoneyInput)
    fields[0]!.vm.$emit('update:modelValue', '10.001')
    fields[1]!.vm.$emit('update:modelValue', '3')
    await flushPromises()
    wrapper.unmount()
    const restored = mount(TransactionForm, { global })
    await flushPromises()
    expect(restored.text()).toContain('10.001')
    const inputs = restored.findAllComponents(MoneyInput)
    for (const [index, value] of [[2, '-1'], [1, '0'], [0, '-1']] as const) {
      const original = inputs[index]!.props('modelValue')
      inputs[index]!.vm.$emit('update:modelValue', value)
      await restored.find('.transaction-submit button').trigger('click')
      expect(restored.emitted('submit')).toBeUndefined()
      inputs[index]!.vm.$emit('update:modelValue', original)
      await flushPromises()
    }
  })

  it('does not expose saving for an unsupported priced entry even via direct edit', async () => {
    const initial = { ...transaction, postings: postings.map(p => ({ ...p, total_price: undefined, price: '7.25' })) }
    const wrapper = mount(TransactionForm, { props: { initial, mode: 'edit' }, global: { plugins: [Vant, createPinia()] } })
    await flushPromises()
    expect(wrapper.text()).toContain('复杂分录仅支持查看')
    expect(wrapper.find('.transaction-submit').exists()).toBe(false)
    expect(wrapper.vm.trySubmitFromDraft()).toBe(false)
  })

  it('blocks partial prices, wrong totals and extra postings', () => {
    for (const lines of [postings.slice(0, 2), [...postings, postings[2]!],
      postings.map(p => ({ ...p, total_price: undefined })),
      postings.map(p => ({ ...p, price_currency: undefined }))]) {
      const draft = draftFromTransaction({ ...transaction, postings: lines })
      expect(draft.readOnly).toBe(true)
      expect(() => toCreateRequest(draft)).toThrow('复杂分录')
    }
  })

  it('keeps decimal precision independently of the displayed rate', () => {
    expect(exchangeRate('1', '6')).toBe('0.1667')
    expect(exchangeRate('1', '0')).toBe('')
    expect(debit('9007199254740993.009', '0.002')).toBe('9007199254740993.011')
    const draft = draftFromTransaction(transaction)
    draft.amount = '725.00001'
    expect(toCreateRequest(draft).postings[1]?.total_price).toBe('725.00001')
  })
})
