import { afterEach, expect, it, vi } from 'vitest'
import { createOperationId, useOperation } from './useOperation'

afterEach(() => vi.unstubAllGlobals())
it('locks the form across timeout, 404, pending and mismatched operation results', async () => {
  const op = useOperation()
  const fetch = vi.fn().mockRejectedValueOnce(new Error('timeout'))
  vi.stubGlobal('fetch', fetch)
  await op.submit('/api/v1/transactions', {})
  const id = op.operationId.value
  for (const response of [
    { ok: false, status: 404 },
    { ok: true, json: async () => ({ operation_id: id, state: 'PROJECTION_PENDING' }) },
    { ok: true, json: async () => ({ operation_id: 'other', state: 'COMPLETED' }) },
  ]) {
    fetch.mockResolvedValueOnce(response)
    await op.check()
    await op.submit('/api/v1/transactions', {})
    expect(op.phase.value).toBe('unconfirmed')
  }
  fetch.mockResolvedValueOnce({ok:true, json: async () => ({ operation_id: id, state: 'COMPLETED', result_id: 'one' })})
  await op.check()
  expect(op.resultId.value).toBe('one')
  expect(op.phase.value).toBe('completed')
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
})

it('exposes a rejected version and locks reset while awaiting confirmation', async () => {
  const op = useOperation()
  const fetch = vi.fn()
    .mockResolvedValueOnce({ status:409, json: async()=>({code:'OPTIMISTIC_LOCK_CONFLICT'}) })
    .mockRejectedValueOnce(new Error('offline'))
  vi.stubGlobal('fetch', fetch)
  await op.submit('/accounts', {})
  expect(op.errorCode.value).toBe('OPTIMISTIC_LOCK_CONFLICT')
  expect(op.phase.value).toBe('failed')
  op.reset()
  expect(op.errorCode.value).toBe('')
  await op.submit('/accounts', {})
  const id = op.operationId.value
  op.reset()
  expect(op.operationId.value).toBe(id)
  expect(op.phase.value).toBe('unconfirmed')
})

it('generates valid UUID v4 operation ids when crypto.randomUUID is unavailable (e.g. HTTP LAN)', async () => {
  const uuidV4Pattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
  vi.stubGlobal('crypto', {
    getRandomValues(arr: Uint8Array) {
      for (let i = 0; i < arr.length; i += 1) arr[i] = (i * 17 + 5) & 0xff
      return arr
    },
  })
  const idFromRandomValues = createOperationId()
  expect(idFromRandomValues).toMatch(uuidV4Pattern)

  const op = useOperation()
  const fetch = vi.fn().mockImplementation(async (_url, init) => ({
    ok: true,
    status: 200,
    json: async () => ({
      operation_id: init.headers['X-Operation-Id'],
      state: 'COMPLETED',
      result_id: 'tx-1',
    }),
  }))
  vi.stubGlobal('fetch', fetch)
  await op.submit('/api/v1/transactions', { amount: '10.00' })
  expect(op.phase.value).toBe('completed')
  expect(op.operationId.value).toMatch(uuidV4Pattern)

  vi.stubGlobal('crypto', undefined)
  expect(createOperationId()).toMatch(uuidV4Pattern)
})
