import { computed, ref, watch } from 'vue'
import { discussionTagName, listDiscussionTags } from '../api/community'
import { errorText } from '../api/transport'
import { useFeedback } from '../i18n/feedback'

export function useDiscussionTags() {
  const search = ref('')
  const defaults = ref<string[]>([])
  const matches = ref<string[]>([])
  const loading = ref(false)
  const error = useFeedback()
  watch(
    search,
    async (term, _, cleanup) => {
      const request = new AbortController()
      cleanup(() => request.abort())
      loading.value = true
      error.value = ''
      try {
        const tags = await listDiscussionTags(term || undefined, request.signal)
        defaults.value = tags.defaults ?? []
        matches.value = tags.matches
      } catch (cause) {
        if (!request.signal.aborted) error.value = () => errorText(cause)
      } finally {
        if (!request.signal.aborted) loading.value = false
      }
    },
    { immediate: true },
  )
  const options = computed(() => [
    ...defaults.value.filter((tag) =>
      [tag, discussionTagName(tag)].some((name) =>
        name.toLowerCase().includes(search.value.toLowerCase()),
      ),
    ),
    ...matches.value,
  ])
  return {
    defaults,
    options,
    loading,
    error,
    find: (term: string) => {
      search.value = term.trim().slice(0, 80)
    },
  }
}
