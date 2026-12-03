import { computed } from 'vue'
import en from 'element-plus/es/locale/lang/en'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { locale } from './index'

export const elementLocale = computed(() => (locale.value === 'en-US' ? en : zhCn))
