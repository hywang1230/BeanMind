<script lang="ts">
export interface SelectOption {
  value: string
  label: string
  hint?: string
  keywords?: string
  disabled?: boolean
}
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { Check, ChevronDown, Search } from 'lucide-vue-next'

const props = withDefaults(defineProps<{
  modelValue: string
  options: SelectOption[]
  ariaLabel?: string
  placeholder?: string
  disabled?: boolean
  searchable?: boolean
  emptyLabel?: string
}>(), {
  placeholder: '请选择',
  disabled: false,
  searchable: true,
})

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const open = ref(false)
const query = ref('')
const activeIndex = ref(-1)
const rootRef = ref<HTMLElement | null>(null)
const triggerRef = ref<HTMLButtonElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const listId = useId()
const panelStyle = ref<Record<string, string>>({ position: 'fixed' })

const selected = computed(() =>
  props.options.find(opt => opt.value === props.modelValue && opt.value !== '') ?? null,
)

const candidateOptions = computed<SelectOption[]>(() =>
  props.emptyLabel ? [{ value: '', label: props.emptyLabel }, ...props.options] : props.options,
)

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return candidateOptions.value
  return candidateOptions.value.filter(opt => {
    if (opt.value === '') return false
    return `${opt.label} ${opt.hint ?? ''} ${opt.keywords ?? ''} ${opt.value}`.toLowerCase().includes(q)
  })
})

function resetActive() {
  const list = filtered.value
  const selectedIdx = list.findIndex(opt => opt.value !== '' && opt.value === props.modelValue)
  activeIndex.value = selectedIdx >= 0 ? selectedIdx : (list.length ? 0 : -1)
}

function updatePosition() {
  const trigger = triggerRef.value
  if (!trigger) return
  const rect = trigger.getBoundingClientRect()
  const vw = window.innerWidth
  const viewport = window.visualViewport
  const margin = 8
  const gap = 6
  const maxWidth = Math.max(200, vw - margin * 2)
  const width = Math.min(Math.max(rect.width, Math.min(260, maxWidth)), maxWidth)
  let left = rect.left
  if (left + width > vw - margin) left = vw - margin - width
  if (left < margin) left = margin
  // iOS may pan the visual viewport without resizing the layout viewport.
  const start = (viewport?.offsetTop ?? 0) + margin
  const end = start + Math.max(0, (viewport?.height ?? window.innerHeight) - 2 * margin)
  const below = Math.max(start, rect.bottom + gap)
  const above = Math.min(end, rect.top - gap)
  const spaceBelow = end - below
  const spaceAbove = above - start
  const openUp = spaceBelow < 180 && spaceAbove > spaceBelow
  const available = openUp ? spaceAbove : spaceBelow
  const maxHeight = Math.min(end - start, 320, Math.max(120, available))
  panelStyle.value = {
    position: 'fixed',
    left: `${Math.round(left)}px`,
    width: `${Math.round(width)}px`,
    maxHeight: `${Math.round(maxHeight)}px`,
    ...(openUp
      ? { bottom: `${Math.round(window.innerHeight - Math.max(above, start + maxHeight))}px` }
      : { top: `${Math.round(Math.min(below, end - maxHeight))}px` }),
  }
}

function onDocumentPointerDown(event: Event) {
  if (!rootRef.value?.contains(event.target as Node)) close(false)
}

function addListeners() {
  window.addEventListener('resize', updatePosition)
  window.visualViewport?.addEventListener('resize', updatePosition)
  window.visualViewport?.addEventListener('scroll', updatePosition)
  window.addEventListener('scroll', updatePosition, true)
  document.addEventListener('pointerdown', onDocumentPointerDown, true)
}

function removeListeners() {
  window.removeEventListener('resize', updatePosition)
  window.visualViewport?.removeEventListener('resize', updatePosition)
  window.visualViewport?.removeEventListener('scroll', updatePosition)
  window.removeEventListener('scroll', updatePosition, true)
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
}

function openPanel() {
  if (props.disabled || open.value) return
  query.value = ''
  resetActive()
  open.value = true
  addListeners()
  nextTick(() => {
    updatePosition()
    listRef.value?.focus({ preventScroll: true })
    scrollActiveIntoView()
  })
}

function close(returnFocus = false) {
  if (!open.value) return
  open.value = false
  removeListeners()
  if (returnFocus) nextTick(() => triggerRef.value?.focus({ preventScroll: true }))
}

function toggle() {
  if (open.value) close(false)
  else openPanel()
}

function choose(option: SelectOption) {
  if (option.disabled) return
  emit('update:modelValue', option.value)
  close(true)
}

function moveActive(step: number) {
  const list = filtered.value
  if (!list.length) return
  let next = activeIndex.value
  if (next < 0 || next >= list.length) next = step > 0 ? -1 : list.length
  for (let guard = 0; guard < list.length; guard += 1) {
    next = (next + step + list.length) % list.length
    if (!list[next]?.disabled) break
  }
  activeIndex.value = next
  scrollActiveIntoView()
}

function scrollActiveIntoView() {
  nextTick(() => {
    const list = listRef.value
    const el = list?.querySelector<HTMLElement>('.as-option.active')
    if (!list || !el) return
    const bounds = list.getBoundingClientRect()
    const item = el.getBoundingClientRect()
    if (item.top < bounds.top) list.scrollTop += item.top - bounds.top
    else if (item.bottom > bounds.bottom) list.scrollTop += item.bottom - bounds.bottom
  })
}

function onPanelKeydown(event: KeyboardEvent) {
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    event.stopPropagation()
    moveActive(1)
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    event.stopPropagation()
    moveActive(-1)
  } else if (event.key === 'Home') {
    event.preventDefault()
    event.stopPropagation()
    activeIndex.value = filtered.value.findIndex(opt => !opt.disabled)
    scrollActiveIntoView()
  } else if (event.key === 'End') {
    event.preventDefault()
    event.stopPropagation()
    for (let i = filtered.value.length - 1; i >= 0; i -= 1) {
      if (!filtered.value[i]?.disabled) { activeIndex.value = i; break }
    }
    scrollActiveIntoView()
  } else if (event.key === 'Enter') {
    event.preventDefault()
    event.stopPropagation()
    const option = filtered.value[activeIndex.value]
    if (option) choose(option)
  } else if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    close(true)
  } else if (event.key === 'Tab') {
    close(false)
  }
}

function onTriggerKeydown(event: KeyboardEvent) {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    openPanel()
  } else if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    event.stopPropagation()
    close(true)
  }
}

watch(query, () => { resetActive() })
watch(() => props.options, () => { if (open.value) resetActive() })
watch(() => props.disabled, disabled => { if (disabled) close(false) })

onBeforeUnmount(removeListeners)
</script>

<template>
  <div ref="rootRef" class="apple-select" :class="{ open }">
    <button
      ref="triggerRef"
      type="button"
      class="as-trigger"
      role="combobox"
      aria-haspopup="listbox"
      :aria-label="ariaLabel"
      :aria-expanded="open"
      :aria-controls="listId"
      :aria-activedescendant="open && activeIndex >= 0 ? `${listId}-opt-${activeIndex}` : undefined"
      :disabled="disabled"
      :title="selected ? (selected.hint ? `${selected.label} · ${selected.hint}` : selected.label) : undefined"
      @click="toggle"
      @keydown="onTriggerKeydown"
    >
      <span class="as-value" :class="{ placeholder: !selected }">
        <template v-if="selected">
          <span class="as-primary">{{ selected.label }}</span>
          <small v-if="selected.hint" class="as-trigger-hint">{{ selected.hint }}</small>
        </template>
        <template v-else>{{ placeholder }}</template>
      </span>
      <ChevronDown class="as-chevron" :size="16" aria-hidden="true" />
    </button>

    <div
      v-if="open"
      class="as-panel"
      :style="panelStyle"
      @keydown="onPanelKeydown"
    >
      <div v-if="searchable" class="as-search">
        <Search :size="14" aria-hidden="true" />
        <input
          v-model="query"
          type="text"
          inputmode="search"
          autocomplete="off"
          spelling="false"
          :placeholder="`搜索${ariaLabel || ''}…`"
          :aria-label="`搜索${ariaLabel || '选项'}`"
          :aria-controls="listId"
          role="searchbox"
        />
      </div>
      <ul
        :id="listId"
        ref="listRef"
        class="as-list"
        role="listbox"
        :aria-label="ariaLabel"
        tabindex="-1"
      >
        <li
          v-for="(opt, idx) in filtered"
          :id="`${listId}-opt-${idx}`"
          :key="opt.value || '__empty'"
          class="as-option"
          :class="{ active: idx === activeIndex, selected: opt.value !== '' && opt.value === modelValue, disabled: opt.disabled }"
          role="option"
          :aria-selected="opt.value !== '' && opt.value === modelValue"
          :aria-disabled="opt.disabled || undefined"
          @mouseenter="activeIndex = idx"
          @click="choose(opt)"
        >
          <span class="as-opt-main">
            <strong>{{ opt.label }}</strong>
            <small v-if="opt.hint">{{ opt.hint }}</small>
          </span>
          <Check v-if="opt.value !== '' && opt.value === modelValue" class="as-check" :size="15" aria-hidden="true" />
        </li>
        <li v-if="!filtered.length" class="as-empty" role="presentation">没有匹配的选项</li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.apple-select { position: relative; min-width: 0; width: 100%; }
.as-trigger {
  width: 100%; min-height: 40px; display: flex; align-items: center; justify-content: space-between; gap: 8px;
  border: 1px solid var(--line); background: var(--surface); color: var(--ink);
  padding: 6px 10px; border-radius: var(--radius-md); font-size: 13.5px; font-weight: 400;
  line-height: 1.35; text-align: left; box-sizing: border-box;
  transition: border-color .15s, background .15s, box-shadow .15s;
}
.as-trigger:hover:not(:disabled) { background: var(--surface); border-color: var(--line-strong); color: var(--ink); }
.as-trigger:active:not(:disabled) { transform: none; }
.open .as-trigger,
.as-trigger:focus-visible {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent);
  outline: none;
}
.as-value {
  flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: stretch; justify-content: center;
  gap: 1px; overflow: hidden;
}
.as-value.placeholder { color: var(--muted-2); }
.as-primary {
  font-size: 13.5px; font-weight: 500; color: var(--ink); line-height: 1.25;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0;
}
.as-value.placeholder .as-primary { color: var(--muted-2); }
.as-trigger-hint {
  font-size: 11px; font-weight: 400; color: var(--muted-2); line-height: 1.2;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0;
}
.as-chevron { flex: none; color: var(--muted-2); transition: transform .15s ease; }
.open .as-chevron { transform: rotate(180deg); }

.as-panel {
  z-index: 60; display: flex; flex-direction: column; gap: 5px; padding: 6px;
  background: var(--surface); color: var(--ink); border: 1px solid var(--line);
  border-radius: 16px; box-shadow: var(--shadow-lg); overflow: hidden;
  box-sizing: border-box; animation: as-pop .12s ease;
}
@keyframes as-pop { from { opacity: 0; transform: translateY(-4px) scale(.99); } to { opacity: 1; transform: none; } }

.as-search {
  flex: none; display: flex; align-items: center; gap: 6px; min-height: 36px; padding: 0 9px;
  border: 1px solid var(--line); background: var(--subtle); color: var(--muted-2);
  border-radius: 10px; transition: border-color .15s, background .15s;
}
.as-search:focus-within { border-color: var(--accent); background: var(--surface); }
.as-search input {
  flex: 1; min-width: 0; min-height: 34px; border: none; background: transparent; color: var(--ink);
  padding: 6px 0; font-size: 13px; outline: none;
}
.as-search input:focus-visible { outline: none; }
.as-search input::placeholder { color: var(--muted-2); }

.as-list {
  list-style: none; margin: 0; padding: 0; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
  display: grid; gap: 2px; align-content: start;
}
.as-list:focus-visible { outline: none; }
.as-option {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  min-height: 46px; padding: 8px 10px; border-radius: 10px; cursor: pointer;
  transition: background .12s ease, color .12s ease;
}
.as-option.active { background: var(--subtle); }
.as-option.selected { background: var(--soft); }
.as-option.disabled { opacity: .45; cursor: default; }
.as-opt-main { display: grid; gap: 2px; min-width: 0; }
.as-opt-main strong {
  font-size: 13.5px; font-weight: 600; color: var(--ink);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.as-option.selected .as-opt-main strong { color: var(--brand-text); }
.as-opt-main small {
  font-size: 11.5px; font-weight: 400; color: var(--muted-2);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.as-check { flex: none; color: var(--accent); }
.as-empty { padding: 14px 10px; text-align: center; font-size: 12.5px; color: var(--muted-2); }

@media (max-width: 767px) {
  .as-trigger { min-height: 44px; padding: 6px 12px; font-size: 16px; }
  .as-primary { font-size: 15px; }
  .as-trigger-hint { font-size: 11.5px; }
  .as-search { min-height: 40px; }
  .as-search input { min-height: 38px; font-size: 16px; }
  .as-option { min-height: 52px; padding: 9px 10px; }
  .as-opt-main strong { font-size: 15px; }
  .as-opt-main small { font-size: 12.5px; }
}

@media (prefers-reduced-motion: reduce) {
  .as-panel { animation: none; }
  .as-chevron, .as-option, .as-trigger { transition: none; }
}
</style>
