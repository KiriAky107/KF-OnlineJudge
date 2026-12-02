import { api } from './client'
import { unwrap } from './transport'

export async function fetchLiveness(signal: AbortSignal) {
  return unwrap(await api.GET('/api/v1/health/live', { signal }))
}
