import { ref } from 'vue'
import { enUS, type Message } from './messages.ts'

export type Locale = 'zh-CN' | 'en-US'
export const locale = ref<Locale>('zh-CN')
const storageKey = 'kf-site-locale'

function applyLocale(value: Locale) {
  locale.value = value
  document.documentElement.lang = value
}

export function initLocale() {
  const restore = () =>
    applyLocale(localStorage.getItem(storageKey) === 'en-US' ? 'en-US' : 'zh-CN')
  restore()
  window.addEventListener('storage', (event) => {
    if (event.key === storageKey || event.key === null) restore()
  })
}

export function setLocale(value: Locale) {
  applyLocale(value)
  localStorage.setItem(storageKey, value)
}

export function t(message: Message, ...values: unknown[]): string {
  const text = locale.value === 'en-US' ? enUS[message] : message
  return values.length
    ? text.replace(/\{(\d+)\}/g, (_, index) => String(values[index] ?? ''))
    : text
}
