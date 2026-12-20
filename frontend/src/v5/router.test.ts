import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { locked, router } from './router'

beforeEach(() => vi.stubGlobal('scrollTo',vi.fn()))
afterEach(() => { locked.value=false; vi.unstubAllGlobals() })
it('prevents route changes while a write is unresolved, including browser navigation',async()=>{
  await router.push('/accounts')
  locked.value=true
  await router.push('/categories')
  expect(router.currentRoute.value.path).toBe('/accounts')
  const event=new Event('beforeunload',{cancelable:true})
  window.dispatchEvent(event)
  expect(event.defaultPrevented).toBe(true)
  locked.value=false
  await router.push('/categories')
  expect(router.currentRoute.value.path).toBe('/categories')
})
