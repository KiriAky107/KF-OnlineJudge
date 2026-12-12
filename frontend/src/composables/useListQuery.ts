import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

// Filters replace the current entry. Only deliberate page changes extend browser history.
export function useListQuery() {
  const route = useRoute()
  const router = useRouter()
  function read(key: string) {
    const value = route.query[key]
    return typeof value === 'string' ? value : ''
  }
  function update(key: string, value?: string) {
    void router.replace({
      query: { ...route.query, [key]: value || undefined, after: undefined, page: undefined },
      state: { cursors: [] },
    })
  }
  function field(key: string) {
    return computed({
      get: () => read(key),
      set: (value: string | undefined) => update(key, value),
    })
  }
  function choice<T extends string>(key: string, options: readonly T[]) {
    return computed({
      get: () => options.find((option) => option === read(key)),
      set: (value: T | undefined) => update(key, value),
    })
  }
  function flag(key: string) {
    return computed({
      get: () => read(key) === '1',
      set: (value: boolean) => update(key, value ? '1' : undefined),
    })
  }
  const after = computed(() => read('after') || undefined)
  const pageNumber = computed(() => {
    const page = Number(read('page'))
    return Number.isInteger(page) && page > 0 && page <= 1_000_000 ? page : 1
  })
  function go(page: number, cursor?: string, cursors: string[] = []) {
    void router.push({
      query: { ...route.query, page: page > 1 ? String(page) : undefined, after: cursor },
      state: { cursors },
    })
  }
  function forward(cursor?: string | null) {
    if (cursor)
      go(pageNumber.value + 1, cursor, [...(history.state?.cursors ?? []), after.value ?? ''])
  }
  function back() {
    const previous: string[] = [...(history.state?.cursors ?? [])]
    // A shared cursor URL has no local history. Its only known predecessor is the first page.
    const cursor = previous.pop()
    go(cursor ? pageNumber.value - 1 : 1, cursor || undefined, previous)
  }
  return { update, field, choice, flag, after, pageNumber, go, forward, back }
}
