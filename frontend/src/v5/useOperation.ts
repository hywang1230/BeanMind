import { ref } from 'vue'

type Phase = 'idle' | 'saving' | 'unconfirmed' | 'completed' | 'failed'

/** A lost response permits only a GET lookup, never another POST. */
export function useOperation() {
  const phase = ref<Phase>('idle')
  const operationId = ref('')
  const resultId = ref<string | null>(null)
  const checking = ref(false)
  const errorCode = ref('')

  function reset() {
    if (phase.value === 'saving' || phase.value === 'unconfirmed') return
    operationId.value = ''
    resultId.value = null
    errorCode.value = ''
    phase.value = 'idle'
  }

  async function interpret(response: Response) {
    if (!response.ok) {
      phase.value = 'unconfirmed'
      return
    }
    const result = await response.json()
    if (result.operation_id !== operationId.value) {
      phase.value = 'unconfirmed'
    } else if (result.state === 'COMPLETED') {
      resultId.value = result.result_id
      phase.value = 'completed'
    } else {
      errorCode.value = result.error_code ?? ''
      phase.value = result.state === 'FAILED' ? 'failed' : 'unconfirmed'
    }
  }

  async function submit(url: string, payload: unknown, options: {method?: string; ifMatch?: string} = {}) {
    if (phase.value !== 'idle' && phase.value !== 'failed') return
    reset()
    operationId.value = crypto.randomUUID()
    phase.value = 'saving'
    try {
      const response = await fetch(url, {
        method: options.method ?? 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Operation-Id': operationId.value,
          ...(options.ifMatch ? { 'If-Match': `"${options.ifMatch}"` } : {}),
        },
        body: JSON.stringify(payload),
      })
      if ([400,404,409,422].includes(response.status)) {
        const data = await response.json().catch(() => ({}))
        errorCode.value = data.code ?? data.detail?.code ?? `HTTP_${response.status}`
        phase.value = 'failed'
      } else await interpret(response)
    } catch {
      phase.value = 'unconfirmed'
    }
  }

  async function check() {
    if (checking.value || phase.value !== 'unconfirmed') return
    checking.value = true
    try {
      await interpret(await fetch(`/api/v1/system/operations/${operationId.value}`, { cache: 'no-store' }))
    } catch {
      phase.value = 'unconfirmed'
    } finally {
      checking.value = false
    }
  }
  return { phase, operationId, resultId, checking, submit, check, errorCode, reset }
}
