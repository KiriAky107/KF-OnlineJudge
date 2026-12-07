import { t } from '../i18n/index.ts'
export function sampleBytes(value: string) {
  return Uint8Array.from(atob(value), (c) => c.charCodeAt(0))
}

export function decodeSample(bytes: Uint8Array) {
  return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
}

export function sample(value: string) {
  const bytes = sampleBytes(value)
  try {
    return decodeSample(bytes)
  } catch {
    return (
      t('字节（十六进制）：') + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join(' ')
    )
  }
}
