import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import { api } from './client'
import type { components, paths } from './generated/schema'
import { assertResponse, csrfHeaders, unwrap } from './transport'

type Schema = components['schemas']
export type Discussion = Schema['DiscussionDetail']
export type DiscussionComment = Schema['DiscussionComment']
export type CommentsPage = Schema['DiscussionCommentsPage']
export type DiscussionKind = Discussion['kind']
export const kindNames = computed<Record<DiscussionKind, string>>(() => ({
  discussion: t('讨论'),
  solution: t('题解'),
}))

export function discussionTagName(tag: string) {
  const defaults = new Map([
    ['chat', t('闲聊')],
    ['help', t('求助')],
    ['suggestion', t('建议')],
    ['log', t('记录')],
    ['solution', t('题解')],
  ])
  return defaults.get(tag) ?? tag
}

export function problemDiscussions(problem: string, code: string, title: string) {
  return { path: '/discussions', query: { problem, code, title } }
}

const discussions = '/api/v1/discussions'
type DiscussionQuery = NonNullable<paths[typeof discussions]['get']['parameters']['query']>
export type DiscussionSort = NonNullable<DiscussionQuery['sort']>
export function discussionFilters(query: Record<string, unknown>) {
  return {
    kind: query.kind === 'discussion' || query.kind === 'solution' ? query.kind : '',
    sort: query.sort === 'likes' ? 'likes' : 'latest',
    tag: typeof query.tag === 'string' ? query.tag : undefined,
    mine: query.mine === '1',
  } as const
}

export function discussionFilterQuery({
  kind,
  sort,
  tag,
  mine,
}: ReturnType<typeof discussionFilters>) {
  return {
    kind: kind || undefined,
    sort: sort === 'latest' ? undefined : sort,
    tag,
    mine: mine ? '1' : undefined,
  }
}
const detail = '/api/v1/discussions/{discussion_id}'
const comments = '/api/v1/discussions/{discussion_id}/comments'
const comment = '/api/v1/discussions/{discussion_id}/comments/{comment_id}'

export async function listDiscussions(query: DiscussionQuery, signal: AbortSignal) {
  return unwrap(await api.GET(discussions, { params: { query }, signal }))
}

export async function listDiscussionTags(search: string | undefined, signal: AbortSignal) {
  return unwrap(
    await api.GET('/api/v1/discussions/tags', { params: { query: { search } }, signal }),
  )
}

export async function uploadDiscussionImage(file: File, signal: AbortSignal) {
  return unwrap(
    await api.POST('/api/v1/discussions/images', {
      headers: { ...csrfHeaders(), 'Content-Type': file.type || 'application/octet-stream' },
      body: file as unknown as string,
      bodySerializer: () => file,
      signal,
    }),
  )
}

export function discussionImageSrc(src: string) {
  return /^\/api\/v1\/discussions\/images\/[0-9a-f]{64}$/.test(src)
    ? (import.meta.env.VITE_API_BASE_URL || '') + src
    : src
}

export async function fetchDiscussion(id: string, signal: AbortSignal) {
  return unwrap(await api.GET(detail, { params: { path: { discussion_id: id } }, signal }))
}

export async function listComments(
  id: string,
  offset: number,
  signal: AbortSignal,
  rootId?: string,
  sort?: DiscussionSort,
) {
  return unwrap(
    await api.GET(comments, {
      params: { path: { discussion_id: id }, query: { offset, root_id: rootId, sort } },
      signal,
    }),
  )
}

export async function createDiscussion(body: Schema['CreateDiscussion'], signal: AbortSignal) {
  return unwrap(await api.POST(discussions, { body, headers: csrfHeaders(), signal }))
}

export async function editDiscussion(
  id: string,
  body: Schema['EditDiscussion'],
  signal: AbortSignal,
) {
  return unwrap(
    await api.PUT(detail, {
      params: { path: { discussion_id: id } },
      body,
      headers: csrfHeaders(),
      signal,
    }),
  )
}

export async function createComment(
  id: string,
  body: Schema['CreateDiscussionComment'],
  signal: AbortSignal,
) {
  return unwrap(
    await api.POST(comments, {
      params: { path: { discussion_id: id } },
      body,
      headers: csrfHeaders(),
      signal,
    }),
  )
}

export async function editComment(
  id: string,
  commentId: string,
  body: Schema['EditDiscussionComment'],
  signal: AbortSignal,
) {
  return unwrap(
    await api.PUT(comment, {
      params: { path: { discussion_id: id, comment_id: commentId } },
      body,
      headers: csrfHeaders(),
      signal,
    }),
  )
}

export async function hideDiscussion(id: string, signal: AbortSignal) {
  assertResponse(
    await api.DELETE(detail, {
      params: { path: { discussion_id: id } },
      headers: csrfHeaders(),
      signal,
    }),
  )
}

export async function hideComment(id: string, commentId: string, signal: AbortSignal) {
  assertResponse(
    await api.DELETE(comment, {
      params: { path: { discussion_id: id, comment_id: commentId } },
      headers: csrfHeaders(),
      signal,
    }),
  )
}

export async function setCommentLike(
  id: string,
  commentId: string,
  liked: boolean,
  signal: AbortSignal,
) {
  return unwrap(
    await api.PUT('/api/v1/discussions/{discussion_id}/comments/{comment_id}/like', {
      params: { path: { discussion_id: id, comment_id: commentId } },
      body: { liked },
      headers: csrfHeaders(),
      signal,
    }),
  )
}
