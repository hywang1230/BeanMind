import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import indexHtml from '../index.html?raw'
import viteConfigSrc from '../vite.config.ts?raw'
import routerSrc from './v5/router.ts?raw'
import appSrc from './v5/App.vue?raw'
import healthSrc from './v5/HealthPage.vue?raw'
import shellSrc from './v5/shell.ts?raw'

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

  it('reads the displayed version from the backend config endpoint without hardcoding', () => {
    const pyproject = readFileSync(resolve(process.cwd(), '../pyproject.toml'), 'utf8')
    const version = /^version\s*=\s*"([^"]+)"/m.exec(pyproject)?.[1]
    expect(version).toBeTruthy()
    expect(JSON.parse(readFileSync(resolve(process.cwd(), 'package.json'), 'utf8')).version).toBeUndefined()
    expect(appSrc).toContain("fetch('/api/config'")
    expect(appSrc).toContain('v{{ appVersion }}')
    expect(shellSrc).toContain('appVersion: Ref<string>')
    expect(healthSrc).toContain('shell?.appVersion')
    expect(healthSrc).not.toMatch(/appVersion\s*=\s*['"]/)
    const offenders = Object.entries(allSources)
      .filter(([, content]) => version && content.includes(version))
      .map(([file]) => file)
    expect(offenders).toEqual([])
  })

  it('uses AppleSelect instead of native select controls in v5', () => {
    const offenders = Object.entries(allSources)
      .filter(([file]) => file.includes('/v5/'))
      .filter(([, content]) => /<select[\s>]|<option[\s>]/.test(content))
      .map(([file]) => file)
    expect(offenders).toEqual([])
  })
})
