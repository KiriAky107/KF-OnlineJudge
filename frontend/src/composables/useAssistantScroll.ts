import { ref, watch, type Ref } from 'vue'

export function useAssistantScroll(
  feed: Ref<HTMLElement | null>,
  content: Ref<HTMLElement | null>,
) {
  const following = ref(true)
  let frame = 0
  let automaticTop: number | undefined

  function advance() {
    frame = 0
    const element = feed.value
    if (!element || !following.value) return
    const bottom = element.scrollHeight - element.clientHeight
    const distance = bottom - element.scrollTop
    if (distance <= 0) return
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    element.scrollTop += reducedMotion || distance < 4 ? distance : Math.max(2, distance * 0.24)
    automaticTop = element.scrollTop
    if (bottom - automaticTop > 1) schedule()
  }

  function schedule() {
    if (!frame && following.value) frame = requestAnimationFrame(advance)
  }

  function sync() {
    const element = feed.value
    if (!element || element.scrollTop === automaticTop) return
    automaticTop = undefined
    following.value = element.scrollHeight - element.clientHeight - element.scrollTop <= 24
  }

  function pause() {
    following.value = false
    automaticTop = undefined
    cancelAnimationFrame(frame)
    frame = 0
  }

  function resume() {
    following.value = true
    schedule()
  }

  watch([feed, content], ([element, messages], _previous, cleanup) => {
    if (!element || !messages) return
    const observer = new ResizeObserver(schedule)
    observer.observe(element)
    observer.observe(messages)
    resume()
    cleanup(() => {
      observer.disconnect()
      pause()
    })
  })

  return { following, sync, pause, resume }
}
