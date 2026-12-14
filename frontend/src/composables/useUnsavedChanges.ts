import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { t } from '../i18n'

// Keep the baseline in component memory only, including when drafts contain credentials.
export function useUnsavedChanges(
  snapshot: () => readonly (string | undefined)[],
  saving: Ref<boolean>,
) {
  const current = computed(snapshot)
  const baseline = ref(current.value)
  const lastSaved = ref('')
  const dirty = computed(() =>
    current.value.some((value, index) => value !== baseline.value[index]),
  )
  const status = computed(() =>
    saving.value
      ? t('正在保存…')
      : dirty.value
        ? t('有未保存的修改')
        : lastSaved.value
          ? t('最近更新于 {0}', lastSaved.value)
          : '',
  )
  function accept(saved = false) {
    baseline.value = current.value
    if (saved) lastSaved.value = new Date().toLocaleTimeString()
  }
  function discard() {
    return !dirty.value || window.confirm(t('尚有未保存的修改，确认放弃？'))
  }
  function unload(event: BeforeUnloadEvent) {
    event.preventDefault()
    event.returnValue = true
  }
  watch(dirty, (changed) => {
    if (changed) window.addEventListener('beforeunload', unload)
    else window.removeEventListener('beforeunload', unload)
  })
  onBeforeUnmount(() => window.removeEventListener('beforeunload', unload))
  onBeforeRouteLeave(discard)
  onBeforeRouteUpdate((to, from) => to.path === from.path || discard())
  return { accept, discard, status, dirty }
}
