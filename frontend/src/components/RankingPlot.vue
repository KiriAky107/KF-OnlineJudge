<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useSiteTheme } from '../composables/useSiteTheme'

const props = defineProps<{
  mode: 'bar' | 'line'
  points: { name: string; value: number }[]
  number: (value: number) => string
  label: string
}>()
const canvas = ref<HTMLCanvasElement>()
const { theme } = useSiteTheme()
let observer: ResizeObserver | undefined

function draw() {
  const plot = canvas.value!
  const { width, height } = plot.getBoundingClientRect()
  const ratio = window.devicePixelRatio
  plot.width = Math.round(width * ratio)
  plot.height = Math.round(height * ratio)
  const context = plot.getContext('2d')!
  context.scale(ratio, ratio)

  const css = getComputedStyle(plot)
  const ink = css.color
  const accent = css.getPropertyValue('--el-color-primary').trim()
  const border = css.getPropertyValue('--el-border-color').trim()
  const values = props.points.map(({ value }) => value)
  const min = Math.min(0, ...values)
  const max = Math.max(0, ...values)
  const step = Math.max(1, Math.ceil((max - min) / 4))
  const lower = Math.floor(min / step) * step
  const upper = Math.max(step, Math.ceil(max / step) * step)
  const ticks = []
  for (let value = lower; value <= upper; value += step) ticks.push(value)
  const top = 19
  const bottom = height - 33
  context.font = `12px ${css.fontFamily}`
  const left =
    14 + Math.max(...ticks.map((value) => context.measureText(props.number(value)).width))
  const right = width - 11
  const slot = (right - left) / props.points.length
  const x = (index: number) => left + slot * (index + 0.5)
  const y = (value: number) => bottom - ((value - lower) * (bottom - top)) / (upper - lower)

  context.textAlign = 'right'
  context.textBaseline = 'middle'
  for (const value of ticks) {
    const line = y(value)
    context.strokeStyle = value ? border : ink
    context.beginPath()
    context.moveTo(left, line)
    context.lineTo(right, line)
    context.stroke()
    context.fillStyle = ink
    context.fillText(props.number(value), left - 7, line)
  }

  if (props.mode === 'line') {
    context.strokeStyle = accent
    context.lineWidth = 2
    context.beginPath()
    props.points.forEach((point, index) => context.lineTo(x(index), y(point.value)))
    context.stroke()
  }

  context.textAlign = 'center'
  for (const [index, { name, value }] of props.points.entries()) {
    const center = x(index)
    const position = y(value)
    context.fillStyle = accent
    if (props.mode === 'bar') {
      const barWidth = Math.min(42, slot * 0.58)
      context.fillRect(
        center - barWidth / 2,
        Math.min(position, y(0)),
        barWidth,
        Math.max(2, Math.abs(position - y(0))),
      )
    } else {
      context.beginPath()
      context.arc(center, position, 4, 0, Math.PI * 2)
      context.fill()
    }
    context.fillStyle = ink
    context.fillText(name, center, bottom + 18, slot - 4)
  }
}

onMounted(() => {
  observer = new ResizeObserver(draw)
  observer.observe(canvas.value!)
})
onBeforeUnmount(() => observer?.disconnect())
watch(theme, draw, { flush: 'post' })
</script>

<template>
  <canvas ref="canvas" role="img" :aria-label="label" />
</template>

<style scoped>
canvas {
  display: block;
  width: 100%;
  height: 14.5rem;
  color: var(--el-text-color-regular);
}
</style>
