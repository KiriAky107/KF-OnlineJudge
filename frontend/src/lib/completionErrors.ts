import type { Message } from '../i18n/messages.ts'
import { t } from '../i18n/index.ts'
import { ApiError, RequestTimeoutError, ResponseReadError } from '../api/transport'

const completionReasons = new Map<string, Message>([
  ['not_configured', '本站未启用语义补全。'],
  ['service_unavailable', '补全服务未就绪。'],
  ['identity service unavailable', '登录服务未就绪。'],
  ['problem_unavailable', '题目版本不可用。'],
  ['contest_disabled', '本场比赛已关闭语义补全。'],
  ['request origin rejected', '当前网址未获准使用语义补全。'],
  ['cross-site request rejected', '补全请求来自其他网站。'],
  ['request token required', '缺少补全请求令牌。'],
  ['request authentication rejected', '补全请求令牌校验失败。'],
  ['authentication required', '语义补全需要登录。'],
  ['source_too_large', '草稿太长，无法分析。'],
  ['invalid_source', '草稿含无效字符。'],
  ['invalid_position', '补全位置无效。'],
  ['invalid request', '补全请求格式错误。'],
  ['editor preamble is too large', '草稿的预处理段过长，无法预热。'],
  ['request body outside byte policy', '补全请求体过大。'],
  ['request body deadline exceeded', '读取补全请求超时。'],
  ['platform mutations unavailable', '平台维护期间暂停补全请求。'],
  ['analysis_failed', '分析器运行失败。'],
  ['invalid_analysis_response', '分析器返回了无效数据。'],
  ['analysis_timeout', '代码分析超时。'],
  ['analysis_busy', '分析器繁忙。'],
  ['language_unavailable', '当前语言的分析器未配置。'],
])

export function completionReason(reason: string | undefined, status?: number) {
  const message = reason === undefined ? undefined : completionReasons.get(reason)
  if (message) return t(message)
  if (status === 401) return t('语义补全需要登录。')
  if (status !== undefined) return t('补全请求失败（HTTP {0}）。', status)
  return t('补全服务未返回原因。')
}

export function completionHttpError(response: Response, error: unknown) {
  const detail = error && typeof error === 'object' && 'detail' in error ? error.detail : undefined
  return completionReason(typeof detail === 'string' ? detail : undefined, response.status)
}

export function completionTransportError(error: unknown) {
  if (error instanceof ApiError && error.status === 401) return t('缺少有效的补全请求令牌。')
  if (error instanceof ResponseReadError) return t('读取补全响应中断。')
  if (
    error instanceof RequestTimeoutError ||
    (error instanceof Error && error.name === 'TimeoutError')
  )
    return t('补全请求超时。')
  if (error instanceof SyntaxError) return t('补全响应格式错误。')
  const cause = error instanceof Error ? error.cause : undefined
  if (cause instanceof TypeError) return t('无法连接补全服务。')
  return t('补全请求出错。')
}
