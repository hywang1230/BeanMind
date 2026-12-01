import { ref } from 'vue'

// Monotonic generation prevents an older status request clearing a newer save.
export const pendingProjection = ref(0)
let generation = 0
export function markProjectionPending() { pendingProjection.value = ++generation }
