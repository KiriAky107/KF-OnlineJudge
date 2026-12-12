import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { paths, components } from '../api/generated/schema'
import { api } from '../api/client'
import { unwrap, errorText } from '../api/transport'
import { useFeedback } from '../i18n/feedback'

type Filters = NonNullable<paths['/api/v1/contest-schedules']['get']['parameters']['query']>

export function useContestPage(filters: () => Filters) {
  const contests = ref<components['schemas']['ContestSchedule'][]>([])
  const now = ref(Date.now())
  const total = ref(0)
  const error = useFeedback()
  const loading = ref(true)
  const revision = ref(0)
  function refresh() {
    revision.value++
  }
  function visibility() {
    if (!document.hidden) refresh()
  }
  onMounted(() => document.addEventListener('visibilitychange', visibility))
  onBeforeUnmount(() => document.removeEventListener('visibilitychange', visibility))
  watch(
    [filters, revision],
    ([query], previous, cleanup) => {
      const controller = new AbortController()
      const { signal } = controller
      let timer: number | undefined
      cleanup(() => {
        controller.abort()
        window.clearTimeout(timer)
      })
      loading.value = true
      error.value = ''
      async function load() {
        try {
          const page = unwrap(
            await api.GET('/api/v1/contest-schedules', { params: { query }, signal }),
          )
          if (signal.aborted) return
          contests.value = page.items
          total.value = page.total
          now.value = Date.parse(page.as_of)
          if (page.next_change_at) {
            const delay = Date.parse(page.next_change_at) - now.value
            timer = window.setTimeout(refresh, Math.min(delay + 50, 2_147_483_647))
          }
        } catch (cause) {
          if (!signal.aborted) error.value = () => errorText(cause)
        } finally {
          if (!signal.aborted) loading.value = false
        }
      }
      if (previous[0] && previous[0].search !== query.search) timer = window.setTimeout(load, 220)
      else void load()
    },
    { immediate: true },
  )
  return { contests, now, total, error, loading, refresh }
}
