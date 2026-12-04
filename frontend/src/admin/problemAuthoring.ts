import type { components } from '../api/generated/schema'
import { decodeAuthoringSample } from '../lib/problemAuthoringReview'
import { t } from '../i18n'

export type PublicSample = components['schemas']['PublicSample']
export type ManualCase = components['schemas']['AuthoringCase']
export type UploadedCase = components['schemas']['UploadedTestCase']
export type StoredCase = components['schemas']['TestCaseInfo']
export type FileCase = StoredCase | UploadedCase
export type TestDraft = {
  mode: 'files' | 'manual'
  files: FileCase[]
  manual: ManualCase[]
}

export const encoder = new TextEncoder()

export function encodeBytes(bytes: Uint8Array) {
  let binary = ''
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192))
  }
  return btoa(binary)
}

export function encodeSample(text: string) {
  const bytes = encoder.encode(text)
  if (bytes.length > 65536) throw new Error(t('单个样例输入或输出最多 64 KiB。'))
  return encodeBytes(bytes)
}

export function previewBytes(base64: string) {
  const binary = atob(base64.slice(0, 684)).slice(0, 512)
  const text = decodeAuthoringSample(btoa(binary))
  const bytes = Array.from(binary, (character) => character.charCodeAt(0))
  const printable = bytes.every(
    (byte) => (byte >= 32 && byte !== 127) || [9, 10, 13].includes(byte),
  )
  return text !== null && printable
    ? text
    : bytes.map((byte) => byte.toString(16).padStart(2, '0')).join(' ')
}

export function byteCount(base64: string) {
  return (base64.length * 3) / 4 - (base64.endsWith('==') ? 2 : Number(base64.endsWith('=')))
}

export function emptyTestDraft(files: FileCase[] = []): TestDraft {
  return { mode: 'files', files, manual: [{ input: '', output: '' }] }
}

export function revisionCases(draft: TestDraft) {
  if (draft.mode === 'files') {
    return draft.files.map((item) => ('case_id' in item ? { case_id: item.case_id } : item))
  }
  return [
    ...draft.files.flatMap((item) => ('case_id' in item ? [{ case_id: item.case_id }] : [])),
    ...draft.manual,
  ]
}

export function maintenanceDetail(result: { response: Response; error?: unknown }) {
  if (result.response.status !== 422 || typeof result.error !== 'object' || !result.error) return
  const detail = 'detail' in result.error ? result.error.detail : undefined
  if (typeof detail === 'string' && detail !== 'invalid request') throw new Error(detail)
}
