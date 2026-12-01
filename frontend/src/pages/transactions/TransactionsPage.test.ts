import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import Vant from 'vant'
import { defineComponent, h, KeepAlive, nextTick, reactive, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { accountsApi } from '../../api/accounts'
import { transactionsApi, type Transaction } from '../../api/transactions'
import { pendingProjection, markProjectionPending } from '../../stores/projectionSync'
import AccountPicker from '../../components/AccountPicker.vue'
import DateRangePickerField from '../../components/DateRangePickerField.vue'
import TransactionsPage from './TransactionsPage.vue'

const replace = vi.fn()
const listQuery = { transaction_type: 'expense', account: 'Expenses:Food', start_date: '2026-07-01', end_date: '2026-07-31', tags: 'food' }
const route = reactive<{ path: string; query: Record<string, string> }>({ path: '/transactions', query: { ...listQuery } })
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ replace }) }))
vi.mock('../../api/accounts', () => ({ accountsApi: { getAccounts: vi.fn() } }))
vi.mock('../../api/transactions', () => ({ transactionsApi: { getTransactions: vi.fn(), getProjectionStatus: vi.fn() } }))
enableAutoUnmount(afterEach)

const item: Transaction = {
  id: 'txn-1', date: '2026-07-01', description: '午餐', payee: '餐厅', transaction_type: 'expense',
  display_amounts: [{ currency: 'CNY', amount: '-20.10' }],
  postings: [{ account: 'Expenses:Food', amount: '20.10', currency: 'CNY' }, { account: 'Assets:Cash', amount: '-20.10', currency: 'CNY' }],
}

describe('TransactionsPage', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    pendingProjection.value = 0
    route.path = '/transactions'
    route.query = { ...listQuery }
    vi.mocked(accountsApi.getAccounts).mockResolvedValue([
      { name: 'Assets:Cash', account_type: 'Assets', currencies: ['CNY'] },
      { name: 'Expenses:Food', account_type: 'Expenses', currencies: ['CNY'] },
    ])
    replace.mockImplementation(({ path, query }) => {
      route.path = path
      route.query = query
    })
  })

  it('hides stale rows, then loads exactly once after confirmation', async () => {
    markProjectionPending()
    let finish!: (value: { projection_state: 'ready' }) => void
    vi.mocked(transactionsApi.getProjectionStatus).mockImplementation(() => new Promise(resolve => { finish = resolve }))
    vi.mocked(transactionsApi.getTransactions).mockResolvedValue({ items: [item], next_cursor: null, has_more: false })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    expect(wrapper.text()).toContain('流水同步中')
    expect(wrapper.text()).not.toContain('暂无交易')
    expect(transactionsApi.getTransactions).not.toHaveBeenCalled()
    finish({ projection_state: 'ready' })
    await flushPromises()
    expect(wrapper.text()).toContain('午餐')
    expect(transactionsApi.getTransactions).toHaveBeenCalledTimes(1)
  })

  it('cancels outstanding status reads on exit', async () => {
    markProjectionPending()
    vi.mocked(transactionsApi.getProjectionStatus).mockImplementation(() => new Promise(() => {}))
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    const signal = vi.mocked(transactionsApi.getProjectionStatus).mock.calls[0]![0]!
    wrapper.unmount()
    expect(signal.aborted).toBe(true)
    expect(transactionsApi.getTransactions).not.toHaveBeenCalled()
  })

  it('restores URL filters and appends the next cursor page when scrolling near the bottom', async () => {
    vi.mocked(transactionsApi.getTransactions)
      .mockResolvedValueOnce({ items: [item], next_cursor: 'next', has_more: true })
      .mockResolvedValueOnce({ items: [{ ...item, id: 'txn-2', description: '购买日用品', payee: '超市' }], next_cursor: null, has_more: false })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    expect(transactionsApi.getTransactions).toHaveBeenCalledWith(expect.objectContaining({ transaction_type: 'expense', account: 'Expenses:Food', start_date: '2026-07-01', end_date: '2026-07-31' }))
    expect(transactionsApi.getTransactions).not.toHaveBeenCalledWith(expect.objectContaining({ tags: 'food' }))
    const scroll = wrapper.find('.page-scroll').element
    Object.defineProperties(scroll, {
      scrollHeight: { configurable: true, value: 1000 },
      clientHeight: { configurable: true, value: 500 },
      scrollTop: { configurable: true, value: 380 },
    })
    await wrapper.find('.page-scroll').trigger('scroll')
    await flushPromises()
    expect(wrapper.text()).toContain('午餐')
    expect(wrapper.text()).toContain('购买日用品')
    expect(wrapper.text()).not.toContain('餐厅')
    expect(wrapper.text()).not.toContain('超市')
    expect(transactionsApi.getTransactions).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: 'next' }))
  })

  it('keeps loaded cursor pages when visiting detail and returning', async () => {
    vi.mocked(transactionsApi.getTransactions)
      .mockResolvedValueOnce({ items: [item], next_cursor: 'next', has_more: true })
      .mockResolvedValueOnce({ items: [{ ...item, id: 'txn-2', description: '第二页交易' }], next_cursor: null, has_more: false })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    const scroll = wrapper.find('.page-scroll').element
    Object.defineProperties(scroll, {
      scrollHeight: { configurable: true, value: 1000 },
      clientHeight: { configurable: true, value: 500 },
      scrollTop: { configurable: true, value: 500 },
    })
    await wrapper.find('.page-scroll').trigger('scroll')
    await flushPromises()

    route.path = '/transactions/txn-2'
    route.query = {}
    await flushPromises()
    route.path = '/transactions'
    route.query = { ...listQuery }
    await flushPromises()

    expect(transactionsApi.getTransactions).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('午餐')
    expect(wrapper.text()).toContain('第二页交易')
  })

  it('restores the internal scroll position after KeepAlive activation', async () => {
    vi.mocked(transactionsApi.getTransactions).mockResolvedValue({ items: [item], next_cursor: null, has_more: false })
    const show = ref(true)
    const host = defineComponent({
      setup: () => () => h(KeepAlive, null, () => show.value ? h(TransactionsPage) : null),
    })
    const wrapper = mount(host, { global: { plugins: [Vant] } })
    await flushPromises()
    const scroll = wrapper.find('.page-scroll').element as HTMLElement
    scroll.scrollTop = 420
    await wrapper.find('.page-scroll').trigger('scroll')

    show.value = false
    await nextTick()
    scroll.scrollTop = 0
    show.value = true
    await nextTick()
    await flushPromises()

    expect((wrapper.find('.page-scroll').element as HTMLElement).scrollTop).toBe(420)
    expect(transactionsApi.getTransactions).toHaveBeenCalledTimes(1)
  })

  it('requests the first page after submitting a new search condition', async () => {
    vi.mocked(transactionsApi.getTransactions)
      .mockResolvedValueOnce({ items: [item], next_cursor: null, has_more: false })
      .mockResolvedValueOnce({ items: [{ ...item, description: '超市购物' }], next_cursor: null, has_more: false })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()

    await wrapper.find('.van-search input').setValue('超市')
    wrapper.findComponent({ name: 'van-search' }).vm.$emit('search', '超市')
    await flushPromises()

    expect(replace).toHaveBeenCalledWith(expect.objectContaining({
      path: '/transactions',
      query: expect.objectContaining({ description: '超市' }),
    }))
    expect(transactionsApi.getTransactions).toHaveBeenCalledTimes(2)
    expect(transactionsApi.getTransactions).toHaveBeenLastCalledWith(expect.objectContaining({ description: '超市' }))
    expect(wrapper.text()).toContain('超市购物')
  })

  it('uses account selection, removes tags, and clears account and dates', async () => {
    vi.mocked(transactionsApi.getTransactions).mockResolvedValue({ items: [item], next_cursor: null, has_more: false })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()

    expect(wrapper.text()).not.toContain('标签')
    expect(wrapper.find('input[placeholder="完整账户名"]').exists()).toBe(false)
    const accountPicker = wrapper.findComponent(AccountPicker)
    expect(accountPicker.props('accounts')).toHaveLength(2)
    expect(accountPicker.props('clearable')).toBe(true)

    accountPicker.vm.$emit('update:modelValue', 'Assets:Cash')
    accountPicker.vm.$emit('change', 'Assets:Cash')
    await flushPromises()
    expect(transactionsApi.getTransactions).toHaveBeenLastCalledWith(expect.objectContaining({ account: 'Assets:Cash' }))

    accountPicker.vm.$emit('update:modelValue', '')
    accountPicker.vm.$emit('change', '')
    await flushPromises()
    expect(replace).toHaveBeenLastCalledWith(expect.objectContaining({
      query: expect.not.objectContaining({ account: expect.anything() }),
    }))

    const dateRangePicker = wrapper.findComponent(DateRangePickerField)
    expect(dateRangePicker.props('startDate')).toBe('2026-07-01')
    expect(dateRangePicker.props('endDate')).toBe('2026-07-31')
    dateRangePicker.vm.$emit('update:startDate', '')
    dateRangePicker.vm.$emit('update:endDate', '')
    dateRangePicker.vm.$emit('change', { startDate: '', endDate: '' })
    await flushPromises()
    expect(replace).toHaveBeenLastCalledWith(expect.objectContaining({
      query: expect.not.objectContaining({
        start_date: expect.anything(),
        end_date: expect.anything(),
      }),
    }))
  })

  it('renders empty and retryable failure states', async () => {
    vi.mocked(transactionsApi.getTransactions).mockRejectedValue({ message: '查询失败' })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    expect(wrapper.text()).toContain('查询失败')
    expect(wrapper.text()).toContain('重试')
  })

  it('renders account titles and puts description under the date', async () => {
    vi.mocked(transactionsApi.getTransactions).mockResolvedValue({
      items: [
        item,
        {
          ...item,
          id: 'expense-without-description',
          description: '  ',
          display_amounts: [{ currency: 'CNY', amount: '-20' }],
          postings: [
            { account: 'Expenses:Food', amount: '10', currency: 'CNY' },
            { account: 'Expenses:Transport', amount: '10', currency: 'CNY' },
            { account: 'Assets:Cash', amount: '-20', currency: 'CNY' },
          ],
        },
        {
          ...item,
          id: 'income-without-description',
          description: undefined,
          transaction_type: 'income',
          display_amounts: [{ currency: 'CNY', amount: '100' }],
          postings: [
            { account: 'Assets:Bank', amount: '100', currency: 'CNY' },
            { account: 'Income:Salary', amount: '-80', currency: 'CNY' },
            { account: 'Income:Bonus', amount: '-20', currency: 'CNY' },
          ],
        },
        {
          ...item,
          id: 'transfer-without-description',
          description: undefined,
          transaction_type: 'transfer',
          display_amounts: [{ currency: 'CNY', amount: '-100' }],
          postings: [
            { account: 'Assets:Cash', amount: '-100', currency: 'CNY' },
            { account: 'Assets:Bank', amount: '100', currency: 'CNY' },
          ],
        },
      ],
      next_cursor: null,
      has_more: false,
    })

    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()

    expect(wrapper.findAll('.transaction-title').map(title => title.text())).toEqual([
      'Food',
      'Food，Transport',
      'Salary，Bonus',
      'Cash，Bank',
    ])
    expect(wrapper.findAll('.van-cell__label').map(label => label.text())).toEqual([
      '2026-07-01午餐',
      '2026-07-01',
      '2026-07-01',
      '2026-07-01',
    ])
    expect(wrapper.findAll('.transaction-note').map(note => note.text())).toEqual(['午餐'])
    expect(wrapper.text()).not.toContain('未命名交易')
    expect(wrapper.text()).not.toContain('餐厅')
  })

  it('renders backend display amounts by currency and actual direction', async () => {
    vi.mocked(transactionsApi.getTransactions).mockResolvedValue({
      items: [
        {
          ...item,
          display_amounts: [
            { currency: 'CNY', amount: '-30.30' },
            { currency: 'USD', amount: '-2.50' },
          ],
        },
        {
          ...item,
          id: 'expense-refund',
          description: '退款',
          display_amounts: [{ currency: 'CNY', amount: '5' }],
        },
        {
          ...item,
          id: 'income-reversal',
          description: '收入冲销',
          transaction_type: 'income',
          display_amounts: [{ currency: 'CNY', amount: '-10' }],
        },
      ],
      next_cursor: null,
      has_more: false,
    })

    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    const amounts = wrapper.findAll('.transaction-list .van-cell__value span')

    expect(amounts.map(value => value.text())).toEqual([
      'CNY -30.30 / USD -2.50',
      'CNY 5',
      'CNY -10',
    ])
    expect(amounts.map(value => value.classes())).toEqual([
      ['negative'],
      ['positive'],
      ['negative'],
    ])
  })

  it('pull-to-refresh reloads the first page', async () => {
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    const callsBefore = vi.mocked(transactionsApi.getTransactions).mock.calls.length
    expect(wrapper.find('.page-with-pull').exists()).toBe(true)
    expect(wrapper.find('.page-scroll').exists()).toBe(true)
    expect(wrapper.find('.van-pull-refresh').exists()).toBe(true)
    await wrapper.findComponent({ name: 'VanPullRefresh' }).vm.$emit('refresh')
    await flushPromises()
    expect(vi.mocked(transactionsApi.getTransactions).mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('keeps the header free of an add button so tabbar can own the entry', async () => {
    vi.mocked(transactionsApi.getTransactions).mockResolvedValue({ items: [item], next_cursor: null, has_more: false })
    const wrapper = mount(TransactionsPage, { global: { plugins: [Vant] } })
    await flushPromises()
    expect(wrapper.find('.fab-add').exists()).toBe(false)
    expect(wrapper.find('.page-header button').exists()).toBe(false)
    expect(wrapper.find('.page-header').text()).toContain('流水')
  })
})
