<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref, useTemplateRef } from 'vue'
import type { components } from '../api/generated/schema'
import { locale, t } from '../i18n'

const props = defineProps<{ days: components['schemas']['TokenDay'][] }>()
const series = [
  { field: 'input_tokens', label: '输入 Token', color: 'var(--accent-ink)' },
  { field: 'cached_input_tokens', label: '缓存输入 Token', color: 'var(--warn-ink)' },
  { field: 'output_tokens', label: '输出 Token', color: 'var(--success-ink)' },
] as const

const plot = useTemplateRef('plot')
const width = ref(720)
const activeDate = ref<string>()
const left = 44
const baseline = 166
const plotHeight = 144
const slot = computed(() => (width.value - left - 8) / Math.max(1, props.days.length))
const barWidth = computed(() => Math.min(22, slot.value / 4.5))
const labelStep = computed(() => Math.max(1, Math.ceil(56 / slot.value)))
const peak = computed(() =>
  Math.max(4, ...props.days.flatMap((day) => series.map(({ field }) => day[field]))),
)
const step = computed(() => Math.ceil(peak.value / 4))
const ticks = computed(() => [0, 1, 2, 3, 4].map((tick) => tick * step.value))
const y = (value: number) => baseline - (value / (step.value * 4)) * plotHeight
const x = (index: number) => left + (index + 0.5) * slot.value
const numbers = computed(() => new Intl.NumberFormat(locale.value))
const compact = computed(
  () => new Intl.NumberFormat(locale.value, { notation: 'compact', maximumFractionDigits: 1 }),
)
const dates = computed(
  () => new Intl.DateTimeFormat(locale.value, { month: 'short', day: 'numeric', timeZone: 'UTC' }),
)
const dateLabel = (date: string) => dates.value.format(new Date(date))
const details = (day: components['schemas']['TokenDay']) => [
  ...series.map(({ field, label }) => `${t(label)}: ${numbers.value.format(day[field])}`),
  `${t('Token 总量')}: ${numbers.value.format(day.total_tokens)}`,
  `${t('模型运行')}: ${numbers.value.format(day.run_count)}`,
  `${t('服务商请求')}: ${numbers.value.format(day.provider_request_count)}`,
]
const selectedIndex = computed(() => props.days.findIndex((day) => day.date === activeDate.value))
const selected = computed(() => props.days[selectedIndex.value])

let resize: ResizeObserver | undefined
onMounted(() => {
  if (!plot.value) return
  resize = new ResizeObserver(([entry]) => {
    if (entry) width.value = Math.max(200, entry.contentRect.width)
  })
  resize.observe(plot.value)
})
onScopeDispose(() => resize?.disconnect())
</script>

<template>
  <div class="token-chart">
    <ul class="legend" :aria-label="t('Token 用量')">
      <li v-for="item in series" :key="item.field">
        <span class="swatch" :style="{ background: item.color }" />{{ t(item.label) }}
      </li>
    </ul>
    <div ref="plot" class="plot">
      <svg :viewBox="`0 0 ${width} 194`" role="group" :aria-label="t('每日趋势')">
        <g v-for="tick in ticks" :key="tick" aria-hidden="true">
          <line :x1="left" :x2="width - 8" :y1="y(tick)" :y2="y(tick)" />
          <text :x="left - 6" :y="y(tick) + 4" text-anchor="end">{{ compact.format(tick) }}</text>
        </g>
        <g
          v-for="(day, index) in days"
          :key="day.date"
          role="img"
          tabindex="0"
          :aria-label="[dateLabel(day.date), ...details(day)].join(' · ')"
          @pointerenter="activeDate = day.date"
          @pointerleave="activeDate = undefined"
          @focus="activeDate = day.date"
          @blur="activeDate = undefined"
        >
          <rect
            :x="x(index) - slot / 2"
            y="16"
            :width="slot"
            :height="baseline - 16"
            :fill="activeDate === day.date ? 'var(--surface-soft)' : 'transparent'"
            fill-opacity="0.55"
          />
          <rect
            v-for="(item, seriesIndex) in series"
            :key="item.field"
            :x="x(index) + (seriesIndex - 1.5) * barWidth * 1.15"
            :y="y(day[item.field])"
            :width="barWidth"
            :height="baseline - y(day[item.field])"
            :fill="item.color"
            rx="1.5"
          />
          <text
            v-if="index % labelStep === 0"
            :x="Math.min(x(index), width - 28)"
            y="186"
            text-anchor="middle"
          >
            {{ dateLabel(day.date) }}
          </text>
        </g>
      </svg>
      <div
        v-if="selected"
        class="tooltip"
        :class="{ 'tooltip--left': x(selectedIndex) > width / 2 }"
        :style="{ left: `${(100 * x(selectedIndex)) / width}%` }"
        aria-hidden="true"
      >
        <strong>{{ dateLabel(selected.date) }}</strong>
        <span v-for="line in details(selected)" :key="line">{{ line }}</span>
      </div>
    </div>
    <p class="admin-muted">{{ t('缓存输入已包含在输入 Token 中。') }}</p>
  </div>
</template>

<style scoped>
.token-chart {
  display: grid;
  gap: 8px;
  min-width: 0;
}
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin: 0;
  padding: 0;
  list-style: none;
  color: var(--secondary-ink);
  font-size: 13px;
}
.legend li {
  display: flex;
  align-items: center;
  gap: 6px;
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 2px;
}
.plot {
  position: relative;
  min-width: 0;
}
svg {
  display: block;
  width: 100%;
}
line {
  stroke: var(--line);
}
text {
  fill: var(--secondary-ink);
  font-size: 11px;
}
.tooltip {
  position: absolute;
  top: 0;
  display: grid;
  gap: 3px;
  max-width: 50%;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--strong-ink);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  pointer-events: none;
  overflow-wrap: anywhere;
}
.tooltip--left {
  transform: translateX(-100%);
}
</style>
