import { api } from './client'
import type { paths } from './generated/schema'
import { unwrap } from './transport'

type RankingQuery = NonNullable<paths['/api/v1/rankings']['get']['parameters']['query']>

export async function getRankings(query: RankingQuery, signal: AbortSignal) {
  return unwrap(await api.GET('/api/v1/rankings', { params: { query }, signal }))
}
