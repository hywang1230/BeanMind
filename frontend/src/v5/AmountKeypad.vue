<script setup lang="ts">
import { Delete } from 'lucide-vue-next'
import { appendAmountKey, type AmountKey } from '../utils/amountExpression'

const props = defineProps<{
  modelValue: string
  disabled?: boolean
  allowNegative?: boolean
  submitLabel?: string
  canSubmit?: boolean
}>()
const emit = defineEmits<{
  'update:modelValue': [value: string]
  submit: []
}>()

function toggleSign() {
  // Negate every term, not just the first operand of a sum.
  const expr = props.modelValue
  const signed = /^[+-]/.test(expr) ? expr : '+' + expr
  emit('update:modelValue', signed.replace(/[+-]/g, op => op === '+' ? '-' : '+').replace(/^\+/, ''))
}

function press(key: AmountKey) {
  if (props.disabled) return
  emit('update:modelValue', appendAmountKey(props.modelValue, key, { allowNegative: !!props.allowNegative }))
}
</script>

<template>
  <div class="keypad" role="group" aria-label="金额计算键盘">
    <button type="button" :disabled="disabled" @click="press('7')">7</button>
    <button type="button" :disabled="disabled" @click="press('8')">8</button>
    <button type="button" :disabled="disabled" @click="press('9')">9</button>
    <button type="button" class="op" aria-label="退格" :disabled="disabled" @click="press('delete')"><Delete :size="18" /></button>

    <button type="button" :disabled="disabled" @click="press('4')">4</button>
    <button type="button" :disabled="disabled" @click="press('5')">5</button>
    <button type="button" :disabled="disabled" @click="press('6')">6</button>
    <button type="button" class="op" aria-label="加号" :disabled="disabled" @click="press('+')">＋</button>

    <button type="button" :disabled="disabled" @click="press('1')">1</button>
    <button type="button" :disabled="disabled" @click="press('2')">2</button>
    <button type="button" :disabled="disabled" @click="press('3')">3</button>
    <button type="button" class="op" aria-label="减号" :disabled="disabled" @click="press('-')">－</button>

    <button type="button" :disabled="disabled" @click="press('.')">.</button>
    <button type="button" :disabled="disabled" @click="press('0')">0</button>
    <button v-if="allowNegative" type="button" class="op" aria-label="切换正负号" :disabled="disabled" @click="toggleSign">±</button>
    <button type="button" class="primary submit" :class="{ wide: !allowNegative }" :disabled="disabled || !canSubmit" @click="emit('submit')">
      {{ submitLabel || '保存' }}
    </button>
  </div>
</template>

<style scoped>
.keypad { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin-top:12px; touch-action:none; user-select:none; -webkit-user-select:none; }
.keypad button { min-height:46px; font-size:18px; background:var(--bg); color:var(--ink); border:1px solid var(--line); border-radius:12px; font-weight:600; touch-action:manipulation; }
.keypad button:hover:not(:disabled) { background:var(--soft); color:var(--accent); }
.keypad .op { color:var(--accent); font-size:20px; }
.keypad .submit { padding-inline:2px; background:var(--accent); color:var(--on); border-color:var(--accent); font-size:16px; }
.keypad .submit.wide { grid-column:span 2; }
.keypad .submit:hover:not(:disabled) { opacity:.92; background:var(--accent); color:var(--on); }
</style>
