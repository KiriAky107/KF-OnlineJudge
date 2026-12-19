import type { components } from '../api/generated/schema'
import { t } from '../i18n/index.ts'

type Request = components['schemas']['RequestCommand']
type View = components['schemas']['CommandView']
const prefix = 'kf-oj:node-command:'
const lifetime = 5 * 60_000

export function clearNodeCommands() {
  try {
    for (const key of Object.keys(sessionStorage))
      if (key.startsWith(prefix)) sessionStorage.removeItem(key)
  } catch {
    // Disabled storage also prevents starting new commands.
  }
}

export function commandJournal(
  owner: string,
  node: string,
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>,
) {
  const key = prefix + node
  function read(now = Date.now()): Request | undefined {
    const raw = storage.getItem(key)
    if (!raw) return
    const entry = JSON.parse(raw)
    if (
      entry?.owner === owner &&
      entry.node === node &&
      now >= entry.created &&
      now - entry.created < lifetime &&
      typeof entry.body?.request_id === 'string'
    )
      return entry.body
    storage.removeItem(key)
  }
  function save(body: Request, now = Date.now()) {
    if (!owner || read(now)) throw new Error(t('状态已变化，请关闭后重新确认。'))
    if (/[a-z0-9_+/=-]{32,}|bearer|password|token|secret|:\/\//i.test(body.reason))
      throw new Error(t('填写操作原因，请勿输入敏感信息'))
    storage.setItem(key, JSON.stringify({ owner, node, body, created: now }))
  }
  function clear(id: string) {
    if (read()?.request_id === id) storage.removeItem(key)
  }
  return { read, save, clear }
}

// A missing receipt can mean that the first POST never arrived. An accepted
// cleanup still needs forwarding. Every other receipt is already authoritative.
export async function reconcileCommand<T extends Pick<View, 'status'>>(
  body: Request,
  lookup: (id: string) => Promise<T | undefined>,
  post: (body: Request) => Promise<T>,
) {
  const current = await lookup(body.request_id)
  if (!current || (body.action === 'force_cleanup' && current.status === 'accepted'))
    return post(body)
  return current
}
