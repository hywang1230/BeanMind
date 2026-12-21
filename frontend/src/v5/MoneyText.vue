<script setup lang="ts">
import { usePreferences } from './preferences'
import { formatAmountDisplay } from '../utils/decimal'

defineProps<{ value: string | null; currency: string }>()
const prefs = usePreferences()
</script>
<template>
  <span class="money">{{ prefs.hidden ? '••••••' : value === null ? '待折算' : `${currency} ${formatAmountDisplay(value, currency === 'JPY' ? 0 : 2)}` }}</span>
</template>
