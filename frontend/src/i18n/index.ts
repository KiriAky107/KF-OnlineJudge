import { readPreference, writePreference } from '../lib/preferences.ts'
import { ref } from 'vue'
import { enUS, type Message } from './messages.ts'

export type Locale = 'zh-CN' | 'en-US'
export const locale = ref<Locale>('zh-CN')
const storageKey = 'kf-site-locale'
let defaultLocale: Locale = 'zh-CN'

function applyLocale(value: Locale) {
  locale.value = value
  document.documentElement.lang = value
}

export function initLocale() {
  restoreLocale()
  window.addEventListener('storage', (event) => {
    if (event.key === storageKey || event.key === null) restoreLocale()
  })
}

function restoreLocale() {
  const saved = readPreference(storageKey)
  applyLocale(saved === 'en-US' || saved === 'zh-CN' ? saved : defaultLocale)
}

export function setDefaultLocale(value: Locale) {
  defaultLocale = value
  restoreLocale()
}

export function setLocale(value: Locale) {
  applyLocale(value)
  writePreference(storageKey, value)
}

export function t(message: Message, ...values: unknown[]): string {
  const text = locale.value === 'en-US' ? enUS[message] : message
  return values.length
    ? text.replace(/\{(\d+)\}/g, (_, index) => String(values[index] ?? ''))
    : text
}
