import { api } from './client'
import { csrfHeaders, unwrap } from './transport'

export async function uploadCarouselImage(file: File, signal: AbortSignal) {
  return unwrap(
    await api.POST('/api/v1/admin/carousel/images', {
      headers: { ...csrfHeaders(), 'Content-Type': file.type },
      body: file as unknown as string,
      bodySerializer: () => file,
      signal,
    }),
  )
}

export function carouselImageSrc(url: string) {
  return url.startsWith('/api/v1/carousel/images/')
    ? (import.meta.env.VITE_API_BASE_URL || '') + url
    : url
}
