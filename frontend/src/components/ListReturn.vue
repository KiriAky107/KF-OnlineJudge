<script setup lang="ts">
import { useRouter } from 'vue-router'
const props = defineProps<{ to: '/problems' | '/submissions' | '/contests' }>()
const router = useRouter()
const previous = history.state?.back
const fromList = typeof previous === 'string' && previous.split(/[?#]/, 1)[0] === props.to
function follow(event: MouseEvent) {
  if (
    !fromList ||
    event.button !== 0 ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey ||
    event.altKey
  )
    return
  event.preventDefault()
  router.back()
}
</script>
<template>
  <RouterLink :to="fromList ? previous : to" @click.capture="follow"><slot /></RouterLink>
</template>
