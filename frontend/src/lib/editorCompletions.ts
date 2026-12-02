import * as monaco from 'monaco-editor/editor/editor.api'
import { api } from '../api/client'
import { ApiError, csrfHeaders, RequestTimeoutError, ResponseReadError } from '../api/transport'

const commonC = `auto break case char const continue default do double else enum extern float for goto if inline int long register return short signed sizeof static struct switch typedef union unsigned void volatile while`
const keywords = new Map<string, string[]>(
  Object.entries({
    c: `${commonC} restrict _Alignas _Alignof _Atomic _Bool _Complex _Generic _Imaginary _Noreturn _Static_assert _Thread_local`,
    cpp: `${commonC} alignas alignof and and_eq asm bitand bitor bool catch char8_t char16_t char32_t class compl concept const_cast consteval constexpr constinit co_await co_return co_yield decltype delete dynamic_cast explicit export false friend mutable namespace new noexcept not not_eq nullptr operator or or_eq private protected public reinterpret_cast requires static_assert static_cast template this thread_local throw true try typeid typename using virtual wchar_t xor xor_eq`,
    python: `False None True and as assert async await break case class continue def del elif else except finally for from global if import in is lambda match nonlocal not or pass raise return try type while with yield`,
    java: `abstract assert boolean break byte case catch char class const continue default do double else enum extends final finally float for goto if implements import instanceof int interface long native new null package permits private protected public record return sealed short static strictfp super switch synchronized this throw throws transient true false try var void volatile while yield`,
    rust: `as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move mut pub ref return self Self static struct super trait true type unsafe use where while`,
  }).map(([language, words]) => [language, words.split(' ')]),
)

type ModelCompletionContext = {
  language: () => string
  semanticVersion: () => string | undefined
  beforeCompletion: () => Promise<void> | undefined
  reportIssue: (issue?: string) => void
  request: number
}

const completionReasons = new Map([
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
  if (message) return message
  if (status === 401) return '语义补全需要登录。'
  if (status !== undefined) return `补全请求失败（HTTP ${status}）。`
  return '补全服务未返回原因。'
}

export function completionHttpError(response: Response, error: unknown) {
  const detail = error && typeof error === 'object' && 'detail' in error ? error.detail : undefined
  return completionReason(typeof detail === 'string' ? detail : undefined, response.status)
}

export function completionTransportError(error: unknown) {
  if (error instanceof ApiError && error.status === 401) return '缺少有效的补全请求令牌。'
  if (error instanceof ResponseReadError) return '读取补全响应中断。'
  if (
    error instanceof RequestTimeoutError ||
    (error instanceof Error && error.name === 'TimeoutError')
  )
    return '补全请求超时。'
  if (error instanceof SyntaxError) return '补全响应格式错误。'
  const cause = error instanceof Error ? error.cause : undefined
  if (cause instanceof TypeError) return '无法连接补全服务。'
  return '补全请求出错。'
}

const models = new WeakMap<monaco.editor.ITextModel, ModelCompletionContext>()
const identifier = /^[A-Za-z_][A-Za-z_0-9]*$/
const maxDocumentLength = 128_000
const semanticLanguages = { c: 'c17', cpp: 'cpp20', python: 'python313', java: 'java21' } as const
type SemanticLanguage = keyof typeof semanticLanguages

function supportsSemantics(language: string | undefined): language is SemanticLanguage {
  return language !== undefined && Object.hasOwn(semanticLanguages, language)
}
let registered = false

export function enableEditorCompletions(
  model: monaco.editor.ITextModel,
  language: () => string,
  semanticVersion: () => string | undefined,
  reportIssue: ModelCompletionContext['reportIssue'],
) {
  const warmup = trackEditorWarmup(model, language, semanticVersion)
  models.set(model, {
    language,
    semanticVersion,
    beforeCompletion: warmup.beforeCompletion,
    reportIssue,
    request: 0,
  })
  if (!registered) registerCompletionProvider()
  return warmup.schedule
}

function registerCompletionProvider() {
  registered = true

  monaco.languages.registerCompletionItemProvider(['cpp', 'python', 'java', 'rust'], {
    triggerCharacters: ['.', '>', ':'],
    provideCompletionItems(model, position, _context, token) {
      const owner = models.get(model)
      const language = owner?.language()
      const words = language ? keywords.get(language) : undefined
      const prefix = model.getWordUntilPosition(position)
      const beforeWord = model.getLineContent(position.lineNumber).slice(0, prefix.startColumn - 1)
      const range = new monaco.Range(
        position.lineNumber,
        prefix.startColumn,
        position.lineNumber,
        model.getWordAtPosition(position)?.endColumn ?? position.column,
      )
      if (/(?:\.|->|::)\s*$/.test(beforeWord)) {
        const id = owner?.semanticVersion()
        if (
          owner &&
          id &&
          supportsSemantics(language) &&
          (language === 'c' || language === 'cpp' || /\.\s*$/.test(beforeWord))
        ) {
          return semanticCandidates(model, position, range, language, id, owner, token)
        }
        return { suggestions: [] }
      }
      if (!words || !identifier.test(prefix.word)) return { suggestions: [] }
      const candidates = new Map<string, monaco.languages.CompletionItemKind>()
      for (const word of words) {
        if (word.startsWith(prefix.word))
          candidates.set(word, monaco.languages.CompletionItemKind.Keyword)
      }
      if (model.getValueLength() <= maxDocumentLength) {
        // The prefix is an ASCII identifier, so it contains no regular expression syntax.
        const results = model.findMatches(
          `\\b${prefix.word}[A-Za-z_0-9]*\\b`,
          false,
          true,
          true,
          null,
          true,
          512,
        )
        for (const { matches } of results) {
          const word = matches?.[0]
          if (word && !candidates.has(word))
            candidates.set(word, monaco.languages.CompletionItemKind.Text)
        }
      }
      return {
        suggestions: Array.from(candidates, ([label, kind]) => ({
          label,
          kind,
          insertText: label,
          range,
        })).filter(({ label }) => label !== prefix.word),
      }
    },
  })
}

const maxPreambleLength = 16 * 1024

function editorPreamble(model: monaco.editor.ITextModel) {
  let source = ''
  let hasInclude = false
  for (
    let number = 1;
    number <= model.getLineCount() && source.length < maxPreambleLength;
    number++
  ) {
    const line = model.getLineContent(number)
    const whitespace = line.match(/^\s*/)?.[0] ?? ''
    if (!/^\s*(?:#.*|\/\/.*|\/\*.*\*\/\s*)?$/.test(line)) {
      // The first non-directive token fixes the same preamble boundary as the full document.
      source += whitespace + ';' + model.getEOL()
      return hasInclude && new TextEncoder().encode(source).byteLength <= maxPreambleLength
        ? source
        : ''
    }
    if (/\\\s*$/.test(line)) return ''
    hasInclude ||= /^\s*#\s*include\b/.test(line)
    source += line + model.getEOL()
  }
  return ''
}

function trackEditorWarmup(
  model: monaco.editor.ITextModel,
  getLanguage: () => string,
  getVersion: () => string | undefined,
) {
  let timer: ReturnType<typeof setTimeout> | undefined
  let pending: Promise<void> | undefined
  let lastAttempt = 0
  let lastKey = ''
  let scheduledKey = ''

  function currentPreamble() {
    const id = getVersion()
    const language = getLanguage()
    if (!id || (language !== 'c' && language !== 'cpp')) return
    const source = editorPreamble(model)
    if (source) return { id, language, source, key: JSON.stringify([id, language, source]) }
  }

  function cancelTimer() {
    clearTimeout(timer)
    timer = undefined
    scheduledKey = ''
  }

  function schedule() {
    if (model.isDisposed()) return
    const draft = currentPreamble()
    if (!draft || (draft.key === lastKey && performance.now() - lastAttempt < 30_000)) {
      cancelTimer()
      return
    }
    if (pending || scheduledKey === draft.key) return
    cancelTimer()
    scheduledKey = draft.key
    timer = setTimeout(() => {
      cancelTimer()
      lastKey = draft.key
      lastAttempt = performance.now()
      pending = api
        .POST('/api/v1/problems/versions/{version_id}/editor-completion', {
          params: { path: { version_id: draft.id } },
          headers: csrfHeaders(),
          signal: AbortSignal.timeout(8_000),
          body: {
            language: draft.language === 'c' ? 'c17' : 'cpp20',
            source: draft.source,
            prepare: true,
            line: 0,
            character: 0,
          },
        })
        .then(
          () => undefined,
          () => undefined,
        )
        .finally(() => {
          pending = undefined
          schedule()
        })
    }, 350)
  }

  model.onDidChangeContent(schedule)
  model.onWillDispose(cancelTimer)
  schedule()
  return {
    schedule,
    beforeCompletion: () => {
      cancelTimer()
      lastKey = currentPreamble()?.key ?? ''
      lastAttempt = performance.now()
      return pending
    },
  }
}

const itemKinds = new Map([
  ['method', monaco.languages.CompletionItemKind.Method],
  ['function', monaco.languages.CompletionItemKind.Function],
  ['field', monaco.languages.CompletionItemKind.Field],
  ['variable', monaco.languages.CompletionItemKind.Variable],
  ['type', monaco.languages.CompletionItemKind.Class],
  ['enum', monaco.languages.CompletionItemKind.Enum],
])

function onlyTypedMemberPrefix(source: string, cursorOffset: number, current: string) {
  const afterCursor = source.slice(cursorOffset)
  return (
    current.length > source.length &&
    current.length <= maxDocumentLength &&
    current.startsWith(source.slice(0, cursorOffset)) &&
    current.endsWith(afterCursor) &&
    /^[A-Za-z_0-9]+$/.test(current.slice(cursorOffset, current.length - afterCursor.length))
  )
}

async function semanticCandidates(
  model: monaco.editor.ITextModel,
  position: monaco.Position,
  range: monaco.Range,
  language: SemanticLanguage,
  id: string,
  owner: ModelCompletionContext,
  token: monaco.CancellationToken,
): Promise<monaco.languages.CompletionList> {
  const empty = { suggestions: [] }
  if (token.isCancellationRequested) return empty
  const request = ++owner.request
  if (model.getValueLength() > maxDocumentLength) {
    owner.reportIssue(completionReason('source_too_large'))
    return empty
  }
  const source = model.getValue()
  if (new TextEncoder().encode(source).byteLength > maxDocumentLength) {
    owner.reportIssue(completionReason('source_too_large'))
    return empty
  }
  owner.reportIssue()
  const warmup = owner.beforeCompletion()
  const version = model.getVersionId()
  const cursorOffset = model.getOffsetAt(position)
  const controller = new AbortController()
  const subscription = token.onCancellationRequested(() => controller.abort())
  const isCurrent = () =>
    !controller.signal.aborted &&
    !model.isDisposed() &&
    owner.request === request &&
    owner.semanticVersion() === id &&
    owner.language() === language &&
    // Monaco can filter suggestions and extend their insertion range as the member is typed.
    (model.getVersionId() === version ||
      onlyTypedMemberPrefix(source, cursorOffset, model.getValue()))
  try {
    if (warmup) await warmup
    if (!isCurrent()) return empty
    const result = await api.POST('/api/v1/problems/versions/{version_id}/editor-completion', {
      params: { path: { version_id: id } },
      headers: csrfHeaders(),
      signal: controller.signal,
      body: {
        language: semanticLanguages[language],
        source,
        prepare: false,
        line: position.lineNumber - 1,
        character: position.column - 1,
      },
    })
    if (!isCurrent()) return empty
    if (!result.response.ok) {
      owner.reportIssue(completionHttpError(result.response, result.error))
      return empty
    }
    const { data } = result
    if (
      !Array.isArray(data) ||
      data.some((item) => typeof item?.name !== 'string' || typeof item.kind !== 'string')
    ) {
      owner.reportIssue('补全响应格式错误。')
      return empty
    }
    return {
      incomplete: true,
      suggestions: data.map(({ name, kind }) => ({
        label: name,
        kind: itemKinds.get(kind) ?? monaco.languages.CompletionItemKind.Text,
        insertText: name,
        range,
      })),
    }
  } catch (error) {
    if (isCurrent()) owner.reportIssue(completionTransportError(error))
    return empty
  } finally {
    subscription.dispose()
  }
}
