<script setup lang="ts">
import { t } from '../i18n'
import { computed, ref } from 'vue'
import type { components } from '../api/generated/schema'

const props = defineProps<{ points: components['schemas']['PracticeDay'][] }>()
const showAccepted = ref(true)
const showTotal = ref(true)
const step = computed(() =>
  Math.max(1, Math.ceil(Math.max(...props.points.map((day) => day.total)) / 4)),
)
const ticks = computed(() => [0, 1, 2, 3, 4].map((n) => n * step.value))
const summary = computed(() =>
  props.points.map((p) => t('{0}：总提交 {1}，通过 {2}', p.day, p.total, p.accepted)).join(' · '),
)
const active = ref<number | null>(null)
const x = (index: number) => 55 + index * 111
const y = (value: number) => 192 - (value / (4 * step.value)) * 155
const line = (field: 'total' | 'accepted') =>
  props.points.map((point, index) => x(index) + ',' + y(point[field])).join(' ')
const selected = computed(() => (active.value === null ? undefined : props.points[active.value]))
</script>
<template>
  <div class="submission-chart">
    <div class="chart-legend">
      <button :aria-pressed="showAccepted" @click="showAccepted = !showAccepted">
        <span class="chart-dot accepted" />{{ t('通过') }}</button
      ><button :aria-pressed="showTotal" @click="showTotal = !showTotal">
        <span class="chart-dot total" />{{ t('总提交') }}</button
      ><span class="muted">{{ t('单位：次') }}</span>
    </div>
    <svg viewBox="0 0 770 240" role="img" :aria-label="summary">
      <g v-for="tick in ticks" :key="tick">
        <line x1="55" x2="721" :y1="y(tick)" :y2="y(tick)" stroke="var(--line)" />
        <text x="42" :y="y(tick) + 4" text-anchor="end">{{ tick }}</text>
      </g>
      <g v-for="(point, index) in points" :key="point.day">
        <text :x="x(index)" y="219" text-anchor="middle">{{ point.day.slice(5) }}</text>
      </g>
      <polyline
        v-if="showTotal"
        :points="line('total')"
        fill="none"
        stroke="#76b5ee"
        stroke-width="2"
        stroke-linejoin="round"
      />
      <polyline
        v-if="showAccepted"
        :points="line('accepted')"
        fill="none"
        stroke="#8ccdab"
        stroke-width="2"
        stroke-linejoin="round"
      />
      <g v-for="(point, index) in points" :key="index">
        <circle
          v-if="showTotal"
          :cx="x(index)"
          :cy="y(point.total)"
          r="3"
          fill="white"
          stroke="#76b5ee"
        />
        <circle
          v-if="showAccepted"
          :cx="x(index)"
          :cy="y(point.accepted)"
          r="3"
          fill="white"
          stroke="#8ccdab"
        />
        <rect
          :x="x(index) - 20"
          y="25"
          width="40"
          height="174"
          fill="transparent"
          @mouseenter="active = index"
          @mouseleave="active = null"
        >
          <title>
            {{ t('{0}：总提交 {1}，通过 {2}', point.day, point.total, point.accepted) }}
          </title>
        </rect>
      </g>
    </svg>
    <p class="chart-detail" aria-live="polite">
      {{
        selected
          ? t('{0}：总提交 {1}，通过 {2}', selected.day, selected.total, selected.accepted)
          : ''
      }}
    </p>
  </div>
</template>
<style scoped>
.chart-legend {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px 20px;
  flex-wrap: wrap;
  font-size: 11px;
  margin-bottom: 10px;
}
.chart-legend button {
  border: 0;
  background: none;
  color: var(--secondary-ink);
  font-size: 12px;
  display: flex;
  gap: 7px;
  align-items: center;
  padding: 3px;
}
.chart-legend button[aria-pressed='false'] {
  opacity: 0.4;
}
.chart-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
}
.accepted {
  background: #8ccdab;
}
.total {
  background: #76b5ee;
}
.submission-chart svg {
  display: block;
  width: 100%;
  height: auto;
}
.submission-chart text {
  font:
    11px Inter,
    'Microsoft YaHei',
    sans-serif;
  fill: var(--muted);
}
.chart-detail {
  text-align: center;
  color: var(--muted);
  font-size: 11px;
  min-height: 20px;
}
@media (max-width: 600px) {
  .submission-chart text {
    font-size: 23px;
  }
}
</style>
