import { createPinia,setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { expect,it } from 'vitest'
import { nextTick } from 'vue'
import MoneyText from './MoneyText.vue'
import { usePreferences } from './preferences'

it('replaces, not blurs, the amount in the DOM',async()=>{
  setActivePinia(createPinia())
  const prefs=usePreferences()
  const view=mount(MoneyText,{props:{currency:'USD',value:'938.98'}})
  expect(view.text()).toContain('938.98')
  prefs.hidden=true
  await nextTick()
  expect(view.text()).toBe('••••••')
  expect(view.html()).not.toContain('938.98')
})
