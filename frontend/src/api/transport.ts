import { t } from '../i18n/index.ts'
import type { Message } from '../i18n/messages.ts'
import { apiErrorMessages } from './errorMessages.ts'

const statusMessages = new Map<number, Message>([
  [400, '请求格式有误。'],
  [401, '请登录。'],
  [403, '请求被拒绝。'],
  [404, '无法访问该资源。'],
  [408, '请求超时。'],
  [409, '请求与当前状态冲突。'],
  [413, '请求内容过大。'],
  [415, '请求格式不受支持。'],
  [422, '请求参数无效。'],
  [429, '请求达到限制。'],
  [500, '服务器内部错误。'],
  [502, '网关未收到有效响应。'],
  [503, '服务暂不可用。'],
  [504, '网关等待服务响应超时。'],
])

function apiErrorText(status: number, reason?: string) {
  const message = (reason && apiErrorMessages.get(reason)) || statusMessages.get(status)
  return message ? t(message) : t('请求失败（HTTP {0}）。', status)
}

export class ApiError extends Error {
  readonly status: number
  readonly reason?: string

  constructor(status: number, reason?: string) {
    super(apiErrorText(status, reason))
    this.status = status
    this.reason = reason
  }
}

export class RequestTimeoutError extends Error {}

export class ResponseReadError extends Error {}

export function rejectSession401({
  schemaPath,
  response,
}: {
  schemaPath: string
  response: Response
}): void {
  if (schemaPath !== '/api/v1/auth/me' || response.status !== 401) return
  // Session identity follows the status even if its error body cannot be read.
  void response.body?.cancel().catch(() => undefined)
  throw new ApiError(401)
}

function requestDeadline(signal: AbortSignal, deadlineMs: number): AbortSignal {
  if (signal.aborted) return signal
  if (typeof AbortSignal.any === 'function' && typeof AbortSignal.timeout === 'function') {
    return AbortSignal.any([signal, AbortSignal.timeout(deadlineMs)])
  }

  // Older mobile WebViews only provide AbortController.
  const controller = new AbortController()
  const cancel = () => {
    clearTimeout(timer)
    controller.abort(signal.reason)
  }
  const timer = setTimeout(() => {
    signal.removeEventListener('abort', cancel)
    controller.abort(new DOMException('Request timed out', 'TimeoutError'))
  }, deadlineMs)
  signal.addEventListener('abort', cancel, { once: true })
  return controller.signal
}

export function boundedFetch(
  fetcher: typeof fetch,
  unauthorized: () => void,
  authorizationVersion: () => number = () => 0,
  deadlineMs = 10000,
): typeof fetch {
  return async (input, init) => {
    const version = authorizationVersion()
    const request = new Request(input, init)
    const signal = requestDeadline(request.signal, deadlineMs)
    try {
      const response = await fetcher(
        new Request(request, {
          credentials: 'same-origin',
          cache: 'no-store',
          signal,
        }),
      )
      if (response.status === 401 && version === authorizationVersion()) unauthorized()
      const method = response.ok ? 'json' : 'text'
      const read = response[method].bind(response)
      Object.defineProperty(response, method, {
        configurable: true,
        value: async () => {
          try {
            return await read()
          } catch (error) {
            if (request.signal.aborted) throw error
            if (signal.aborted && signal.reason?.name === 'TimeoutError') {
              throw new RequestTimeoutError(t('读取响应超时。'), { cause: error })
            }
            if (error instanceof TypeError) {
              throw new ResponseReadError(t('读取服务器响应中断。'), { cause: error })
            }
            throw error
          }
        },
      })
      return response
    } catch (error) {
      if (request.signal.aborted) throw error
      if (signal.aborted && signal.reason?.name === 'TimeoutError') {
        throw new RequestTimeoutError(t('请求超时。'), { cause: error })
      }
      throw new Error(t('无法连接服务器。'), { cause: error })
    }
  }
}

export function assertResponse({ response, error }: { response: Response; error?: unknown }): void {
  if (response.ok) return
  const detail = error && typeof error === 'object' && 'detail' in error ? error.detail : undefined
  throw new ApiError(
    response.status,
    typeof detail === 'string' && apiErrorMessages.has(detail) ? detail : undefined,
  )
}

export function unwrap<T>(result: { data?: T; response: Response; error?: unknown }): T {
  assertResponse(result)
  if (result.data === undefined) throw new Error(t('服务响应缺少数据。'))
  return result.data
}

export function csrfHeaders(): Record<string, string> {
  const token = document.cookie
    .split('; ')
    .find((v) => v.startsWith('kf_csrf='))
    ?.slice(8)
  if (!token || !/^[0-9a-f]{64}$/.test(token)) throw new ApiError(401, 'request token required')
  return { 'X-CSRF-Token': token }
}

export function errorText(error: unknown): string {
  if (error instanceof ApiError) return apiErrorText(error.status, error.reason)
  if (error instanceof Error && error.name === 'TimeoutError') return t('请求超时。')
  if (error instanceof SyntaxError) return t('服务响应格式错误。')
  if (error instanceof TypeError) return t('无法完成请求。')
  return error instanceof Error && error.message ? error.message : t('请求失败，原因未知。')
}
