import { api } from './client'
import { csrfHeaders, unwrap } from './transport'

export async function uploadStatementImage(file: File, signal: AbortSignal) {
  return unwrap(
    await api.POST('/api/v1/admin/statement-images', {
      headers: { ...csrfHeaders(), 'Content-Type': file.type },
      body: file as unknown as string,
      bodySerializer: () => file,
      signal,
    }),
  )
}

export function statementImageSrc(src: string, version?: string, contest?: string) {
  const match = /^\/api\/v1\/(?:admin\/statement-images|discussions\/images)\/([0-9a-f]{64})$/.exec(
    src,
  )
  if (!match) return src
  const base = import.meta.env.VITE_API_BASE_URL || ''
  if (!version) return base + src
  const scope = contest
    ? 'contests/' + encodeURIComponent(contest) + '/problems'
    : 'problems/versions'
  return base + '/api/v1/' + scope + '/' + version + '/images/' + match[1]
}
