import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

export const usePreferences = defineStore('v5-preferences', () => {
  const dark = ref(localStorage.getItem('bm-dark') === '1')
  const hidden = ref(localStorage.getItem('bm-private') === '1')
  watch(dark, value => localStorage.setItem('bm-dark', value ? '1' : '0'))
  watch(hidden, value => localStorage.setItem('bm-private', value ? '1' : '0'))
  return { dark, hidden }
})
