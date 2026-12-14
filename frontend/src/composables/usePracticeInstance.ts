import { ref, watch } from 'vue'
import { api } from '../api/client'
import { useSession } from './useSession'

// Guest-facing catalog responses stay public. Only look up the signed-in
// learner's copy after the requested publication is available.
export function usePracticeInstance(source: () => string | undefined, community = false) {
  const { user } = useSession()
  const instance = ref<string>()
  watch(
    [source, () => user.value?.id],
    async ([id, owner], _, cleanup) => {
      instance.value = undefined
      if (!owner || !id) return
      const controller = new AbortController()
      cleanup(() => controller.abort())
      try {
        const { data } = await api.GET('/api/v1/trainings/instances/{source_id}', {
          params: { path: { source_id: id }, query: { community } },
          signal: controller.signal,
        })
        if (!controller.signal.aborted && data) instance.value = data
      } catch {
        // Save/start remains idempotent if the optional lookup is unavailable.
      }
    },
    { immediate: true, flush: 'sync' },
  )
  return instance
}
