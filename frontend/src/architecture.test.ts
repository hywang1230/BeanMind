import { describe, expect, it } from 'vitest'
import indexHtml from '../index.html?raw'
import pkgJson from '../package.json?raw'
import viteConfigSrc from '../vite.config.ts?raw'
import routerSrc from './v5/router.ts?raw'
import healthSrc from './v5/HealthPage.vue?raw'

const allSources = import.meta.glob(
  ['./**/*.ts', './**/*.vue', '!./**/*.test.ts', '!./test/**', '!./**/__tests__/**'],
  {
    query: '?raw',
    import: 'default',
    eager: true,
  },
) as Record<string, string>

describe('Frontend v5 architecture invariants', () => {
  it('mounts v5 as default entry, lazy-loads all routes, and guards unresolved writes', () => {
    expect(indexHtml).toContain('/src/v5/main.ts')

    // All v5 routes are lazy-loaded via dynamic import()
    const lazyPages = routerSrc.match(/\(\)\s*=>\s*import\(['"]\.\/[A-Za-z0-9]+Page\.vue['"]\)/g) ?? []
    expect(lazyPages.length).toBeGreaterThanOrEqual(10)

    // Unmatched routes redirect cleanly to /home
    expect(routerSrc).toContain("path: '/:pathMatch(.*)*', redirect: '/home'")

    // Unconfirmed/saving write blocks navigation & unload
    expect(routerSrc).toContain('router.beforeEach(() => !locked.value)')
    expect(routerSrc).toContain("window.addEventListener('beforeunload'")
  })

  it('forbids parseFloat, eval, Function(), and AI/LLM references in all frontend source files', () => {
    const offenders: string[] = []
    for (const [file, content] of Object.entries(allSources)) {
      if (/\bparseFloat\s*\(/.test(content)) offenders.push(`${file}: parseFloat`)
      if (/\beval\s*\(/.test(content)) offenders.push(`${file}: eval`)
      if (/\bnew\s+Function\s*\(/.test(content)) offenders.push(`${file}: new Function`)
      if (/\b(?:llm_enabled|LLM_API_KEY|openai|anthropic)\b/i.test(content)) offenders.push(`${file}: AI reference`)
    }
    expect(offenders).toEqual([])
  })

  it('enforces PWA prompt updates and denies /api and /health caching', () => {
    expect(viteConfigSrc).toContain("registerType: 'prompt'")
    expect(viteConfigSrc).toContain('navigateFallbackDenylist')
    expect(viteConfigSrc).toMatch(/\\\/api/)
    expect(viteConfigSrc).toMatch(/\\\/health/)
    expect(viteConfigSrc).not.toContain('runtimeCaching')
    expect(viteConfigSrc).not.toMatch(/backgroundSync/i)
  })

  it('keeps frontend version aligned at 5.0.0', () => {
    const pkg = JSON.parse(pkgJson)
    expect(pkg.version).toBe('5.0.0')
    expect(healthSrc).toContain("appVersion = '5.0.0'")
  })

  it('uses AppleSelect instead of native select controls in v5', () => {
    const offenders = Object.entries(allSources)
      .filter(([file]) => file.includes('/v5/'))
      .filter(([, content]) => /<select[\s>]|<option[\s>]/.test(content))
      .map(([file]) => file)
    expect(offenders).toEqual([])
  })
})
