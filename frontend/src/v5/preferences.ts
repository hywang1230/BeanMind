import { defineStore } from 'pinia'
import { computed, onScopeDispose, ref, watch } from 'vue'

export type ThemeMode = 'system' | 'light' | 'dark'

function readInitialTheme(): ThemeMode {
  const saved = localStorage.getItem('bm-theme')
  if (saved === 'system' || saved === 'light' || saved === 'dark') return saved
  const legacy = localStorage.getItem('bm-dark')
  if (legacy === '1') return 'dark'
  if (legacy === '0') return 'light'
  return 'system'
}

export const usePreferences = defineStore('v5-preferences', () => {
  const theme = ref<ThemeMode>(readInitialTheme())
  const hidden = ref(localStorage.getItem('bm-private') === '1')

  const mediaQuery = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null
  const systemDark = ref(mediaQuery?.matches ?? false)

  const onMediaChange = (event: MediaQueryListEvent) => {
    systemDark.value = event.matches
  }
  if (mediaQuery) {
    if (typeof mediaQuery.addEventListener === 'function') {
      mediaQuery.addEventListener('change', onMediaChange)
      onScopeDispose(() => mediaQuery.removeEventListener('change', onMediaChange))
    } else if (typeof mediaQuery.addListener === 'function') {
      mediaQuery.addListener(onMediaChange)
      onScopeDispose(() => mediaQuery.removeListener(onMediaChange))
    }
  }

  const dark = computed(() => theme.value === 'dark' || (theme.value === 'system' && systemDark.value))

  function setTheme(mode: ThemeMode) {
    theme.value = mode
  }

  function cycleTheme() {
    theme.value = theme.value === 'system' ? 'light' : theme.value === 'light' ? 'dark' : 'system'
  }

  watch(theme, value => {
    localStorage.setItem('bm-theme', value)
    if (value === 'system') localStorage.removeItem('bm-dark')
    else localStorage.setItem('bm-dark', value === 'dark' ? '1' : '0')
  }, { flush: 'sync' })

  watch(dark, isDark => {
    if (typeof document === 'undefined') return
    document.documentElement.style.colorScheme = isDark ? 'dark' : 'light'
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    if (meta) meta.content = isDark ? '#161618' : '#f5f5f7'
  }, { immediate: true })

  watch(hidden, value => localStorage.setItem('bm-private', value ? '1' : '0'))

  return { theme, dark, hidden, setTheme, cycleTheme }
})
