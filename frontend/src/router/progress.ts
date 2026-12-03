import { ref } from 'vue'
import type { Router, RouteLocationNormalized } from 'vue-router'

export const navigating = ref(false)
export function trackNavigation(router: Router) {
  let pending: RouteLocationNormalized | undefined
  router.beforeEach((to) => {
    pending = to
    navigating.value = true
  })
  function finish(to: RouteLocationNormalized) {
    if (to === pending) {
      pending = undefined
      navigating.value = false
    }
  }
  router.afterEach(finish)
  router.onError((_error, to) => finish(to))
}
