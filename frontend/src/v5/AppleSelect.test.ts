import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AppleSelect, { type SelectOption } from './AppleSelect.vue'
import { accountSelectOption, type Account } from './accounts'

const options: SelectOption[] = [
  { value: 'Liabilities:XYK-信用卡:招行:经典白', label: '经典白', hint: '信用卡 · 招行', keywords: 'Liabilities:XYK-信用卡:招行:经典白 招行 经典白' },
  { value: 'Assets:Bank:Savings', label: '工资卡', hint: '银行存款 · Bank', keywords: 'Assets:Bank:Savings 工资卡' },
  { value: 'Assets:WeChat', label: '微信零钱', hint: '电子钱包', keywords: 'Assets:WeChat 微信零钱' },
]

enableAutoUnmount(afterEach)

describe('AppleSelect', () => {
  it('keeps search visible when the keyboard shrinks and pans the viewport', async () => {
    const viewport = Object.assign(new EventTarget(), { offsetTop: 0, height: 800 })
    vi.stubGlobal('visualViewport', viewport)
    try {
      const wrapper = mount(AppleSelect, { props: { modelValue: '', options }, attachTo: document.body })
      const trigger = wrapper.get('button')
      vi.spyOn(trigger.element, 'getBoundingClientRect').mockReturnValue(new DOMRect(12, 300, 320, 44))
      await trigger.trigger('click')
      await flushPromises()
      const input = wrapper.get<HTMLInputElement>('input')
      input.element.focus()
      await input.setValue('银行')
      const panel = wrapper.get<HTMLElement>('.as-panel').element
      viewport.height = 400
      viewport.dispatchEvent(new Event('resize'))
      await flushPromises()
      expect(panel.style.bottom).toBe((window.innerHeight - 294) + 'px')
      expect(panel.style.maxHeight).toBe('286px')
      viewport.offsetTop = 380
      viewport.dispatchEvent(new Event('scroll'))
      await flushPromises()
      expect(panel.style.top).toBe('388px')
      expect(panel.style.bottom).toBe('')
      expect(document.activeElement).toBe(input.element)
      expect(input.element.value).toBe('银行')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('formats accounts with a friendly primary name and compact path hint', () => {
    const card: Pick<Account, 'name' | 'alias' | 'kind'> = {
      name: 'Liabilities:XYK-信用卡:招行:经典白', alias: '经典白', kind: 'credit',
    }
    const formatted = accountSelectOption(card)
    expect(formatted.value).toBe(card.name)
    expect(formatted.label).toBe('经典白')
    expect(formatted.hint).toBe('信用卡 · 招行')
    expect(formatted.keywords).toContain('Liabilities:XYK-信用卡:招行:经典白')
    expect(formatted.keywords).toContain('招行')
  })

  it('uses a friendly label for system accounts when alias repeats the leaf', () => {
    const opening: Pick<Account, 'name' | 'alias' | 'kind'> = {
      name: 'Equity:Opening-Balances', alias: 'Opening-Balances', kind: 'equity',
    }
    const formatted = accountSelectOption(opening)
    expect(formatted.label).toBe('期初余额')
    expect(formatted.hint).toBe('权益')
    expect(formatted.keywords).toContain('Equity:Opening-Balances')
  })

  it('shows selected primary and hint, filters by search, and emits the original value', async () => {
    const wrapper = mount(AppleSelect, {
      props: { modelValue: options[0]!.value, options, ariaLabel: '资金账户' },
      attachTo: document.body,
    })
    const trigger = wrapper.get('[role="combobox"][aria-label="资金账户"]')
    expect(trigger.text()).toContain('经典白')
    expect(trigger.text()).toContain('信用卡 · 招行')

    await trigger.trigger('click')
    await flushPromises()
    const search = wrapper.get('input[role="searchbox"]')
    expect(document.activeElement).not.toBe(search.element)
    const listed = wrapper.findAll('[role="option"]')
    expect(listed).toHaveLength(3)
    expect(listed[0]!.text()).toContain('经典白')
    expect(listed[0]!.text()).toContain('信用卡 · 招行')

    await search.setValue('招行')
    await flushPromises()
    expect(wrapper.findAll('[role="option"]')).toHaveLength(1)
    expect(wrapper.get('[role="option"]').text()).toContain('经典白')

    await search.setValue('不存在')
    await flushPromises()
    expect(wrapper.findAll('[role="option"]')).toHaveLength(0)
    expect(wrapper.text()).toContain('没有匹配的选项')

    await search.setValue('银行')
    await flushPromises()
    await wrapper.get('[role="option"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toEqual([['Assets:Bank:Savings']])
    expect(wrapper.find('[role="listbox"]').exists()).toBe(false)
  })

  it('supports keyboard navigation, Enter selection, Escape close, and outside click close', async () => {
    const wrapper = mount(AppleSelect, {
      props: { modelValue: '', options, ariaLabel: '账户', placeholder: '选择账户' },
      attachTo: document.body,
    })
    const trigger = wrapper.get('[role="combobox"][aria-label="账户"]')
    expect(trigger.text()).toContain('选择账户')
    await trigger.trigger('click')
    await flushPromises()

    const search = wrapper.get('input[role="searchbox"]')
    await search.trigger('keydown', { key: 'ArrowDown' })
    expect(wrapper.findAll('[role="option"]')[1]!.classes()).toContain('active')
    await search.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toEqual([['Assets:Bank:Savings']])
    expect(wrapper.find('[role="listbox"]').exists()).toBe(false)

    await trigger.trigger('click')
    await flushPromises()
    await wrapper.get('input[role="searchbox"]').trigger('keydown', { key: 'ArrowUp' })
    expect(wrapper.findAll('[role="option"]')[2]!.classes()).toContain('active')
    await wrapper.get('input[role="searchbox"]').trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(wrapper.find('[role="listbox"]').exists()).toBe(false)

    await trigger.trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="listbox"]').exists()).toBe(true)
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await flushPromises()
    expect(wrapper.find('[role="listbox"]').exists()).toBe(false)
  })
})
