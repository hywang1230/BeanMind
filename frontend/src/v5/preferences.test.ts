import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePreferences } from './preferences'

function stubMatchMedia(initialDark: boolean) {
  let matches = initialDark
  const listeners = new Set<(event: MediaQueryListEvent) => void>()
  const mql = {
    get matches() { return matches },
    media: '(prefers-color-scheme: dark)',
    addEventListener: (_type: string, cb: (event: MediaQueryListEvent) => void) => { listeners.add(cb) },
    removeEventListener: (_type: string, cb: (event: MediaQueryListEvent) => void) => { listeners.delete(cb) },
  }
  vi.stubGlobal('matchMedia', vi.fn(() => mql))
  return {
    setDark(next: boolean) {
      matches = next
      listeners.forEach(cb => cb({ matches: next } as MediaQueryListEvent))
    },
  }
}

describe('usePreferences theme auto-matching', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('defaults to system mode and tracks OS prefers-color-scheme changes', () => {
    const media = stubMatchMedia(true)
    const prefs = usePreferences()
    expect(prefs.theme).toBe('system')
    expect(prefs.dark).toBe(true)

    media.setDark(false)
    expect(prefs.dark).toBe(false)

    media.setDark(true)
    expect(prefs.dark).toBe(true)
  })

  it('cycles system -> light -> dark -> system and persists choice', () => {
    stubMatchMedia(false)
    const prefs = usePreferences()
    expect(prefs.theme).toBe('system')

    prefs.cycleTheme()
    expect(prefs.theme).toBe('light')
    expect(prefs.dark).toBe(false)
    expect(localStorage.getItem('bm-theme')).toBe('light')

    prefs.cycleTheme()
    expect(prefs.theme).toBe('dark')
    expect(prefs.dark).toBe(true)
    expect(localStorage.getItem('bm-theme')).toBe('dark')

    prefs.cycleTheme()
    expect(prefs.theme).toBe('system')
    expect(prefs.dark).toBe(false)
    expect(localStorage.getItem('bm-theme')).toBe('system')
  })

  it('preserves legacy bm-dark preference when bm-theme is not set', () => {
    localStorage.setItem('bm-dark', '1')
    stubMatchMedia(false)
    const prefs = usePreferences()
    expect(prefs.theme).toBe('dark')
    expect(prefs.dark).toBe(true)
  })
})
