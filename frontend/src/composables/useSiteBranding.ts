import { computed, shallowRef, watchEffect } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { setDefaultLocale } from '../i18n'

type Branding = components['schemas']['SiteBranding']
const refreshKey = 'kf-site-branding-refresh'
let version = 0
export const defaultBrandLogo = `${import.meta.env.BASE_URL}images/kf-logo.svg`
export const siteBranding = shallowRef<Branding>()
export const siteName = computed(() => siteBranding.value?.site_name ?? 'KF OnlineJudge')
export const siteLogo = computed(() => siteImageSrc(siteBranding.value?.logo_url))

export function siteImageSrc(path: string | null | undefined) {
  return path ? (import.meta.env.VITE_API_BASE_URL || '') + path : defaultBrandLogo
}

async function loadSiteBranding() {
  const request = ++version
  const { data } = await api.GET('/api/v1/site/branding')
  if (data && request === version) siteBranding.value = data
}

export function applySiteBranding(branding: Branding) {
  version++
  siteBranding.value = { ...branding }
  try {
    localStorage.setItem(refreshKey, `${Date.now()}-${version}`)
  } catch {
    // The current page still updates when browser storage is unavailable.
  }
}

export function initSiteBranding() {
  const reload = () => void loadSiteBranding().catch(() => {})
  reload()
  window.addEventListener('focus', reload)
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) reload()
  })
  window.addEventListener('storage', (event) => {
    if (event.key === refreshKey) reload()
  })
  const icon = document.querySelector<HTMLLinkElement>('link[rel="icon"]')
  watchEffect(() => {
    const branding = siteBranding.value
    setDefaultLocale(branding?.default_locale ?? 'zh-CN')
    const href = siteImageSrc(branding?.favicon_url ?? branding?.logo_url)
    if (icon && icon.getAttribute('href') !== href) icon.href = href
  })
}
