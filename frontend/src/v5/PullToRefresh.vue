<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowDown, RefreshCw } from 'lucide-vue-next'

const props = withDefaults(defineProps<{
  disabled?: boolean
  threshold?: number
  maxPull?: number
  minDurationMs?: number
  onRefresh: () => Promise<void> | void
}>(), {
  disabled: false,
  threshold: 56,
  maxPull: 88,
  minDurationMs: 380,
})

const rootEl = ref<HTMLElement | null>(null)
const pullDistance = ref(0)
const state = ref<'idle' | 'pulling' | 'ready' | 'refreshing'>('idle')

let tracking = false
let axis: 'x' | 'y' | null = null
let startX = 0
let startY = 0

function isMobileViewport(): boolean {
  if (typeof window === 'undefined') return false
  if (typeof window.matchMedia === 'function') {
    return window.matchMedia('(max-width: 767px)').matches
  }
  return window.innerWidth <= 767
}

function getWindowScrollTop(): number {
  return window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0
}

function hasBlockingOverlay(target: EventTarget | null): boolean {
  if (document.querySelector('[role="dialog"]')) return true
  if (!(target instanceof Element)) return false
  return !!target.closest('[role="dialog"], .v5-shade, .shade, .more-sheet, .drawer')
}

function hasScrolledAncestor(target: EventTarget | null): boolean {
  let node = target instanceof Element ? target : null
  while (node && node !== document.body && node !== document.documentElement) {
    if (node.scrollTop > 0) {
      const style = window.getComputedStyle(node)
      if (style.overflowY === 'auto' || style.overflowY === 'scroll' || style.overflowY === 'overlay') {
        return true
      }
    }
    node = node.parentElement
  }
  return false
}

function onTouchStart(event: TouchEvent) {
  if (props.disabled || state.value === 'refreshing' || !isMobileViewport()) return
  if (event.touches.length !== 1) return
  if (getWindowScrollTop() > 0) return
  if (hasBlockingOverlay(event.target) || hasScrolledAncestor(event.target)) return
  const touch = event.touches[0]!
  startX = touch.clientX
  startY = touch.clientY
  tracking = true
  axis = null
}

function onTouchMove(event: TouchEvent) {
  if (!tracking || state.value === 'refreshing') return
  if (event.touches.length !== 1) {
    resetPull()
    return
  }
  const touch = event.touches[0]!
  const dx = touch.clientX - startX
  const dy = touch.clientY - startY

  if (axis === null) {
    if (Math.abs(dx) < 6 && Math.abs(dy) < 6) return
    if (Math.abs(dx) > Math.abs(dy) || dy <= 0) {
      tracking = false
      axis = 'x'
      return
    }
    if (getWindowScrollTop() > 0) {
      tracking = false
      return
    }
    axis = 'y'
  }

  if (dy <= 0) {
    pullDistance.value = 0
    state.value = 'idle'
    return
  }

  if (event.cancelable) event.preventDefault()
  const damped = Math.min(props.maxPull, Math.round(dy * 0.48))
  pullDistance.value = damped
  state.value = damped >= props.threshold ? 'ready' : 'pulling'
}

function resetPull() {
  tracking = false
  axis = null
  pullDistance.value = 0
  state.value = 'idle'
}

async function onTouchEnd() {
  if (!tracking) return
  tracking = false
  axis = null
  if (pullDistance.value < props.threshold) {
    pullDistance.value = 0
    state.value = 'idle'
    return
  }
  state.value = 'refreshing'
  pullDistance.value = 48
  const wait = props.minDurationMs > 0
    ? new Promise<void>(resolve => setTimeout(resolve, props.minDurationMs))
    : Promise.resolve()
  try {
    await Promise.all([Promise.resolve(props.onRefresh()), wait])
  } finally {
    pullDistance.value = 0
    state.value = 'idle'
  }
}

const statusText = computed(() => {
  if (state.value === 'refreshing') return '正在刷新…'
  if (state.value === 'ready') return '释放立即刷新'
  return '下拉刷新'
})

const indicatorStyle = computed(() => ({
  height: `${pullDistance.value}px`,
  opacity: pullDistance.value > 0 ? Math.min(1, pullDistance.value / 36) : 0,
}))

onMounted(() => {
  const el = rootEl.value
  if (!el) return
  el.addEventListener('touchstart', onTouchStart, { passive: true })
  el.addEventListener('touchmove', onTouchMove, { passive: false })
  el.addEventListener('touchend', onTouchEnd, { passive: true })
  el.addEventListener('touchcancel', resetPull, { passive: true })
})

onBeforeUnmount(() => {
  const el = rootEl.value
  if (!el) return
  el.removeEventListener('touchstart', onTouchStart)
  el.removeEventListener('touchmove', onTouchMove)
  el.removeEventListener('touchend', onTouchEnd)
  el.removeEventListener('touchcancel', resetPull)
})
</script>

<template>
  <div ref="rootEl" class="ptr-root" :class="{ dragging: state === 'pulling' || state === 'ready' }">
    <div
      class="ptr-indicator"
      :class="state"
      :style="indicatorStyle"
      role="status"
      aria-live="polite"
      :aria-hidden="state === 'idle'"
    >
      <RefreshCw v-if="state === 'refreshing'" :size="16" class="ptr-spin" />
      <ArrowDown v-else :size="16" class="ptr-arrow" :class="{ flipped: state === 'ready' }" />
      <span>{{ statusText }}</span>
    </div>
    <slot />
  </div>
</template>

<style scoped>
.ptr-root {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.ptr-indicator {
  display: none;
}
@media (max-width: 767px) {
  .ptr-indicator {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    overflow: hidden;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--muted);
    user-select: none;
    transition: height .2s ease, opacity .2s ease;
  }
  .ptr-root.dragging .ptr-indicator {
    transition: none;
  }
  .ptr-indicator.ready,
  .ptr-indicator.refreshing {
    color: var(--accent);
  }
  .ptr-arrow {
    transition: transform .18s ease;
  }
  .ptr-arrow.flipped {
    transform: rotate(180deg);
  }
  .ptr-spin {
    animation: ptr-rotate .8s linear infinite;
  }
}
@keyframes ptr-rotate {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
