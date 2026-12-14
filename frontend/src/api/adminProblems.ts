import { api, adminBulkApi, uploadFetch } from './client'
import { csrfHeaders, unwrap } from './transport'
import type { components } from './generated/schema'
export type ImportDetail = components['schemas']['ProblemImportDetail']
export type ManagedProblem = components['schemas']['MaintainedProblem']
export type PublishRequest = components['schemas']['PublishCandidate']
export type AvailabilityRequest = components['schemas']['ChangeProblemAvailability']
export type Candidate = components['schemas']['CandidatePreview']
export type Version = components['schemas']['MaintainedVersion']
export type AuditEvent = components['schemas']['MaintenanceAuditEvent']

export const adminProblems = {
  editor: async (id: string, signal: AbortSignal) =>
    unwrap(
      await api.GET('/api/v1/admin/problems/{problem_id}/editor', {
        params: { path: { problem_id: id } },
        signal,
      }),
    ),
  revise: async (id: string, body: components['schemas']['ReviseProblem'], signal: AbortSignal) =>
    unwrap(
      await api.POST('/api/v1/admin/problems/{problem_id}/revisions', {
        params: { path: { problem_id: id } },
        body,
        headers: csrfHeaders(),
        signal,
      }),
    ),
  learningMetadata: async (versionId: string, signal: AbortSignal) =>
    unwrap(
      await api.GET('/api/v1/admin/problem-versions/{version_id}/learning-metadata', {
        params: { path: { version_id: versionId } },
        signal,
      }),
    ),
  updateLearningMetadata: async (
    versionId: string,
    body: components['schemas']['LearningMetadataUpdate'],
    signal: AbortSignal,
  ) =>
    unwrap(
      await api.PUT('/api/v1/admin/problem-versions/{version_id}/learning-metadata', {
        params: { path: { version_id: versionId } },
        body,
        signal,
        headers: csrfHeaders(),
      }),
    ),
  capabilities: async (signal: AbortSignal) =>
    unwrap(await api.GET('/api/v1/admin/problem-imports/capabilities', { signal })),
  page: async (
    signal: AbortSignal,
    after?: string,
    enabled?: boolean,
    filters?: {
      visibility?: ManagedProblem['visibility']
      difficulty?: string
      judge_mode?: 'standard' | 'spj' | 'interactive'
      search?: string
      limit?: number
    },
  ) =>
    unwrap(
      await api.GET('/api/v1/admin/problems', {
        signal,
        params: { query: { after, enabled, limit: 20, ...filters } },
      }),
    ),
  bySlug: async (slug: string, signal: AbortSignal) =>
    unwrap(
      await api.GET('/api/v1/admin/problem-slugs/{slug}', { signal, params: { path: { slug } } }),
    ),
  detail: async (id: string, signal: AbortSignal) =>
    unwrap(
      await api.GET('/api/v1/admin/problems/{problem_id}', {
        signal,
        params: { path: { problem_id: id } },
      }),
    ),
  versions: async (id: string, signal: AbortSignal, before?: number) =>
    unwrap(
      await api.GET('/api/v1/admin/problems/{problem_id}/versions', {
        signal,
        params: { path: { problem_id: id }, query: { before, limit: 20 } },
      }),
    ),
  imports: async (signal: AbortSignal, after?: string) =>
    unwrap(
      await api.GET('/api/v1/admin/problem-imports', {
        signal,
        params: { query: { after, limit: 20 } },
      }),
    ),
  import: async (id: string, signal: AbortSignal) =>
    unwrap(
      await api.GET('/api/v1/admin/problem-imports/{operation_id}', {
        signal,
        params: { path: { operation_id: id } },
      }),
    ),
  create: async (body: components['schemas']['CreateProblemImport'], signal: AbortSignal) =>
    unwrap(
      await api.POST('/api/v1/admin/problem-imports', { body, signal, headers: csrfHeaders() }),
    ),
  upload: async (
    id: string,
    file: File,
    signal: AbortSignal,
    progress: (percent: number) => void,
  ) =>
    unwrap(
      await adminBulkApi.PUT('/api/v1/admin/problem-imports/{operation_id}/archive', {
        signal,
        params: { path: { operation_id: id } },
        headers: { ...csrfHeaders(), 'Content-Type': 'application/zip' },
        body: file as unknown as string,
        fetch: uploadFetch(file, progress),
        bodySerializer: (value) => value as unknown as Blob,
      }),
    ),
  discard: async (id: string, signal: AbortSignal) =>
    unwrap(
      await api.POST('/api/v1/admin/problem-imports/{operation_id}/discard', {
        signal,
        params: { path: { operation_id: id } },
        headers: csrfHeaders(),
      }),
    ),
  publish: async (body: PublishRequest, signal: AbortSignal) =>
    unwrap(
      await api.POST('/api/v1/admin/problem-publications', {
        signal,
        body,
        headers: csrfHeaders(),
      }),
    ),
  availability: async (
    id: string,
    enabled: boolean,
    body: AvailabilityRequest,
    signal: AbortSignal,
  ) => {
    const options = { signal, body, params: { path: { problem_id: id } }, headers: csrfHeaders() }
    return unwrap(
      enabled
        ? await api.POST('/api/v1/admin/problems/{problem_id}/restore', options)
        : await api.POST('/api/v1/admin/problems/{problem_id}/disable', options),
    )
  },
  receipt: async (id: string, signal: AbortSignal) =>
    unwrap(
      await api.GET('/api/v1/admin/problem-maintenance/{operation_id}', {
        signal,
        params: { path: { operation_id: id } },
      }),
    ),
  audit: async (signal: AbortSignal, before?: string) =>
    unwrap(
      await api.GET('/api/v1/admin/maintenance-audit', {
        signal,
        params: { query: { before, limit: 20 } },
      }),
    ),
}
