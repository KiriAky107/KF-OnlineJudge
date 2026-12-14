import createClient from 'openapi-fetch'
import type { paths } from './generated/schema'
import { boundedFetch, rejectSession401 } from './transport'

let expired: () => void = () => {}
let authorizationVersion = 0
export function advanceAuthorization() {
  authorizationVersion++
}
export function onUnauthorized(handler: () => void) {
  expired = handler
}

export const api = createClient<paths>({
  baseUrl: import.meta.env.VITE_API_BASE_URL || '',
  fetch: boundedFetch(
    globalThis.fetch.bind(globalThis),
    () => expired(),
    () => authorizationVersion,
  ),
})
api.use({ onResponse: rejectSession401 })

// Bounded administrator uploads and account batches can take longer than ordinary requests.
export const adminBulkApi = createClient<paths>({
  baseUrl: import.meta.env.VITE_API_BASE_URL || '',
  fetch: boundedFetch(
    globalThis.fetch.bind(globalThis),
    () => expired(),
    () => authorizationVersion,
    40000,
  ),
})

// Upload the original Blob directly. Keep the normal deadline, session and CSRF handling.
export function uploadFetch(file: File, progress: (percent: number) => void) {
  return boundedFetch(
    (input) =>
      new Promise<Response>((resolve, reject) => {
        const request = input as Request
        const xhr = new XMLHttpRequest()
        const abort = () => xhr.abort()
        xhr.open(request.method, request.url)
        request.headers.forEach((value, name) => xhr.setRequestHeader(name, value))
        xhr.upload.onprogress = (event) => {
          if (event.lengthComputable) progress(Math.floor((event.loaded * 100) / event.total))
        }
        xhr.upload.onload = () => progress(100)
        xhr.onload = () =>
          resolve(
            new Response(xhr.status === 204 ? null : xhr.responseText, {
              status: xhr.status,
              headers: {
                'Content-Type': xhr.getResponseHeader('Content-Type') || 'application/json',
              },
            }),
          )
        xhr.onerror = () => reject(new TypeError())
        xhr.onabort = () => reject(request.signal.reason)
        xhr.onloadend = () => request.signal.removeEventListener('abort', abort)
        request.signal.throwIfAborted()
        request.signal.addEventListener('abort', abort, { once: true })
        xhr.send(file)
      }),
    () => expired(),
    () => authorizationVersion,
    40000,
  )
}
