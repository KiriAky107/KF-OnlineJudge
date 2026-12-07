export type MarkdownFormat = { before: string; after: string; placeholder: string; block?: boolean }

export function markdownImage(url: string, description: string) {
  const alt = description
    .trim()
    .replace(/\s+/g, ' ')
    .replace(/[\\[\]`*_~&<>$]/g, '\\$&')
  return `![${alt}](${url})`
}

export function insertMarkdown(
  source: string,
  input: HTMLTextAreaElement,
  { before, after, placeholder }: MarkdownFormat,
  limit: number,
  useSelection = true,
) {
  const { selectionStart, selectionEnd } = input
  const inner = (useSelection && source.slice(selectionStart, selectionEnd)) || placeholder
  const value =
    source.slice(0, selectionStart) + before + inner + after + source.slice(selectionEnd)
  if (value.length > limit) return
  const start = selectionStart + before.length
  return { value, start, end: start + inner.length }
}
