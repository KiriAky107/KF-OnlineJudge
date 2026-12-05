import { api } from './client'
import type { paths } from './generated/schema'
import { unwrap } from './transport'

type TeamRankingQuery = NonNullable<paths['/api/v1/rankings/teams']['get']['parameters']['query']>
type RankingQuery = NonNullable<paths['/api/v1/rankings']['get']['parameters']['query']>

export async function getRankings(query: RankingQuery, signal: AbortSignal) {
  return unwrap(await api.GET('/api/v1/rankings', { params: { query }, signal }))
}

export async function getTeamRankings(query: TeamRankingQuery, signal: AbortSignal) {
  return unwrap(await api.GET('/api/v1/rankings/teams', { params: { query }, signal }))
}
