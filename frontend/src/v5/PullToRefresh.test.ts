import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PullToRefresh from './PullToRefresh.vue'

enableAutoUnmount(afterEach)

function stubViewport(mobile: boolean) {
  vi.stubGlobal('matchMedia', vi.fn().mockImplementation((query: string) => ({
    matches: mobile && query.includes('767px'),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })))
}

function dispatchTouch(el: Element, type: string, clientX: number, clientY: number) {
  const event = new Event(type, { bubbles: true, cancelable: true }) as TouchEvent
  Object.defineProperty(event, 'touches', {
    value: type === 'touchend' || type === 'touchcancel' ? [] : [{ clientX, clientY }],
  })
  el.dispatchEvent(event)
  return event
}

afterEach(() => {
  vi.unstubAllGlobals()
  Object.defineProperty(window, 'scrollY', { value: 0, configurable: true })
  document.body.innerHTML = ''
})

describe('PullToRefresh', () => {
  it('triggers onRefresh on mobile after pulling past threshold and releasing', async () => {
    stubViewport(true)
    let resolveRefresh!: () => void
    const onRefresh = vi.fn(() => new Promise<void>(resolve => { resolveRefresh = resolve }))
    const wrapper = mount(PullToRefresh, {
      props: { onRefresh, minDurationMs: 0 },
      slots: { default: '<div class="content">账本内容</div>' },
      attachTo: document.body,
    })

    const root = wrapper.get('.ptr-root').element
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 100, 160)
    await flushPromises()
    expect(wrapper.get('.ptr-indicator').text()).toContain('下拉刷新')

    dispatchTouch(root, 'touchmove', 100, 240)
    await flushPromises()
    expect(wrapper.get('.ptr-indicator').text()).toContain('释放立即刷新')

    dispatchTouch(root, 'touchend', 100, 240)
    await flushPromises()
    expect(onRefresh).toHaveBeenCalledTimes(1)
    expect(wrapper.get('.ptr-indicator').text()).toContain('正在刷新…')

    resolveRefresh()
    await flushPromises()
    expect(wrapper.get('.ptr-indicator').attributes('aria-hidden')).toBe('true')
  })

  it('does not refresh when released before reaching threshold', async () => {
    stubViewport(true)
    const onRefresh = vi.fn()
    const wrapper = mount(PullToRefresh, {
      props: { onRefresh, minDurationMs: 0 },
      slots: { default: '<div>内容</div>' },
      attachTo: document.body,
    })

    const root = wrapper.get('.ptr-root').element
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 100, 150)
    dispatchTouch(root, 'touchend', 100, 150)
    await flushPromises()
    expect(onRefresh).not.toHaveBeenCalled()
    expect(wrapper.get('.ptr-indicator').attributes('aria-hidden')).toBe('true')
  })

  it('ignores pull gestures when scrolled, horizontal, disabled, in dialog, or on desktop', async () => {
    const onRefresh = vi.fn()
    stubViewport(true)
    const wrapper = mount(PullToRefresh, {
      props: { onRefresh, minDurationMs: 0 },
      slots: { default: '<div>内容</div>' },
      attachTo: document.body,
    })
    const root = wrapper.get('.ptr-root').element

    // Scrolled down
    Object.defineProperty(window, 'scrollY', { value: 40, configurable: true })
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 100, 260)
    dispatchTouch(root, 'touchend', 100, 260)
    await flushPromises()
    expect(onRefresh).not.toHaveBeenCalled()

    // Horizontal swipe
    Object.defineProperty(window, 'scrollY', { value: 0, configurable: true })
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 240, 120)
    dispatchTouch(root, 'touchend', 240, 120)
    await flushPromises()
    expect(onRefresh).not.toHaveBeenCalled()

    // Disabled
    await wrapper.setProps({ disabled: true })
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 100, 260)
    dispatchTouch(root, 'touchend', 100, 260)
    await flushPromises()
    expect(onRefresh).not.toHaveBeenCalled()

    // Dialog open
    await wrapper.setProps({ disabled: false })
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    document.body.appendChild(dialog)
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 100, 260)
    dispatchTouch(root, 'touchend', 100, 260)
    await flushPromises()
    expect(onRefresh).not.toHaveBeenCalled()
    dialog.remove()

    // Desktop viewport
    stubViewport(false)
    dispatchTouch(root, 'touchstart', 100, 100)
    dispatchTouch(root, 'touchmove', 100, 260)
    dispatchTouch(root, 'touchend', 100, 260)
    await flushPromises()
    expect(onRefresh).not.toHaveBeenCalled()
  })
})
