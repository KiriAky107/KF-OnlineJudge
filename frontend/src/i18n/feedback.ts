import { computed, shallowRef, toValue } from 'vue'

// Keep a visible notice in the current language without repeating the action that produced it.
export function useFeedback() {
  const message = shallowRef<string | (() => string)>('')
  return computed({
    get: () => toValue(message.value),
    set: (value: string | (() => string)) => {
      message.value = value
    },
  })
}
