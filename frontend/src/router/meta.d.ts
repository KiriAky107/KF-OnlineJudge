import 'vue-router'
import type { Message } from '../i18n/messages'

declare module 'vue-router' {
  interface RouteMeta {
    title?: Message
    viewKey?: string
  }
}
