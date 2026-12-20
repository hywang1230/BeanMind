import { afterEach, expect, it, vi } from 'vitest'
import { useOperation } from './useOperation'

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
