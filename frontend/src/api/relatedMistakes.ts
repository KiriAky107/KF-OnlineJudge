import { api } from './client'
import type { components } from './generated/schema'
import { unwrap } from './transport'

export type MistakeLink = components['schemas']['PersonalMistakeLink']

export async function relatedMistakes(
  context: 'submission' | 'problem',
  ids: string[],
  signal: AbortSignal,
): Promise<MistakeLink[]> {
  if (!ids.length) return []
  try {
    return unwrap(
      await api.GET('/api/v1/learning/agent/mistakes/related', {
        params: { query: { context, ids: [...new Set(ids)] } },
        signal,
      }),
    )
  } catch {
    return []
  }
}
