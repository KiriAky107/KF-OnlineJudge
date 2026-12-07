<script setup lang="ts">
import { t } from '../i18n'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { TagCanvas } from '@misskey-dev/tagcanvas-es'
import { useSiteTheme } from '../composables/useSiteTheme'

const props = defineProps<{ tags: Record<string, number> }>()
const emit = defineEmits<{ select: [tag: string] }>()
const stage = ref<HTMLDivElement>()
const canvas = ref<HTMLCanvasElement>()
const source = ref<HTMLDivElement>()
const width = ref(300)
const ready = ref(false)
const viewMode = ref<'sphere' | 'list'>('sphere')
const rotationEnabled = ref(true)
const interaction = ref<'follow' | 'drag'>('drag')
const visible = ref(false)
const hidden = ref(false)
const { theme } = useSiteTheme()

const sortedTags = computed(() =>
  Object.entries(props.tags).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])),
)
const sphereTags = computed(() => sortedTags.value.slice(0, 42))
const stageHeight = 370

const colors = computed(() =>
  theme.value === 'dark'
    ? ['#94caff', '#a0b9ec', '#84c7dc', '#b8c6e1']
    : ['#2878ca', '#5077b3', '#42729a', '#587799'],
)

const fontSize = computed(() => {
  const textArea = sphereTags.value.reduce((sum, [tag]) => sum + tag.length + 2, 0)
  const radius = Math.max(45, (Math.min(width.value, stageHeight) - 36) / 2)
  return Math.max(
    13,
    Math.min(20, Math.sqrt((4 * Math.PI * radius ** 2 * 0.24) / Math.max(1, textArea * 1.25))),
  )
})

let cloud: TagCanvas | undefined
let resizeObserver: ResizeObserver | undefined
let intersectionObserver: IntersectionObserver | undefined
let motionQuery: MediaQueryList | undefined
let resizeTimer: number | undefined

function syncAnimation() {
  if (viewMode.value !== 'sphere' || !visible.value || hidden.value) cloud?.pause()
  else cloud?.resume()
}

function rebuild() {
  cloud?.destroy()
  cloud = undefined
  ready.value = false
  if (
    viewMode.value !== 'sphere' ||
    !canvas.value ||
    !stage.value ||
    !source.value ||
    !sphereTags.value.length
  ) {
    return
  }
  const ratio = Math.min(2, window.devicePixelRatio || 1)
  canvas.value.width = Math.round(width.value * ratio)
  canvas.value.height = Math.round(stageHeight * ratio)
  const styles = getComputedStyle(stage.value)
  try {
    cloud = new TagCanvas(canvas.value, {
      tagContainer: source.value,
      hideTags: false,
      shape: 'sphere',
      textColor: null,
      textFont: styles.fontFamily,
      textHeight: fontSize.value * ratio,
      weight: sphereTags.value.length > 1,
      weightFrom: 'data-weight',
      weightMode: 'size',
      weightSizeMin: (fontSize.value - 2) * ratio,
      weightSizeMax: (fontSize.value + 3) * ratio,
      bgColor: null,
      bgOutline: null,
      padding: 6 * ratio,
      outlineColor: styles.getPropertyValue('--blue').trim() || '#409eff',
      outlineThickness: 1.5 * ratio,
      outlineRadius: 12 * ratio,
      outlineOffset: 3 * ratio,
      outlineMethod: 'outline',
      minBrightness: 0.35,
      maxBrightness: 1,
      depth: 0.65,
      zoom: 1.12,
      maxSpeed: rotationEnabled.value ? 0.018 : 0,
      initial: rotationEnabled.value ? [0.12, -0.06] : [0, 0],
      decel: 0.95,
      dragControl: interaction.value === 'drag',
      dragThreshold: 4,
      freezeActive: true,
      freezeDecel: true,
      wheelZoom: false,
      noTagsMessage: false,
      activeAudio: false,
      txtScale: 2,
    })
    ready.value = true
    syncAnimation()
  } catch {
    ready.value = false
  }
}

function updateVisibility() {
  hidden.value = document.hidden
}

function updateMotionPreference() {
  if (motionQuery?.matches) rotationEnabled.value = false
}

watch([sphereTags, width, viewMode, rotationEnabled, interaction, theme], rebuild, {
  flush: 'post',
})
watch([viewMode, visible, hidden], syncAnimation)

onMounted(() => {
  if (!stage.value) return
  width.value = stage.value.getBoundingClientRect().width
  motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
  rotationEnabled.value = !motionQuery.matches
  motionQuery.addEventListener('change', updateMotionPreference)
  updateVisibility()
  document.addEventListener('visibilitychange', updateVisibility)
  resizeObserver = new ResizeObserver(([entry]) => {
    if (!entry) return
    const next = Math.round(entry.contentRect.width)
    if (next === Math.round(width.value)) return
    window.clearTimeout(resizeTimer)
    resizeTimer = window.setTimeout(() => {
      width.value = next
    }, 120)
  })
  resizeObserver.observe(stage.value)
  intersectionObserver = new IntersectionObserver(([entry]) => {
    visible.value = !!entry?.isIntersecting
  })
  intersectionObserver.observe(stage.value)
  rebuild()
})

onBeforeUnmount(() => {
  window.clearTimeout(resizeTimer)
  cloud?.destroy()
  resizeObserver?.disconnect()
  intersectionObserver?.disconnect()
  motionQuery?.removeEventListener('change', updateMotionPreference)
  document.removeEventListener('visibilitychange', updateVisibility)
})
</script>

<template>
  <div class="tag-sphere">
    <div
      ref="stage"
      class="tag-sphere-stage"
      role="group"
      :aria-label="viewMode === 'sphere' ? t('球形题目标签') : t('题目标签')"
    >
      <template v-if="viewMode === 'sphere'">
        <canvas
          v-show="ready"
          ref="canvas"
          class="sphere-canvas"
          :class="{ draggable: interaction === 'drag' }"
          role="img"
          :aria-label="
            t(
              '球形标签云，{0}，点击标签筛选题目。键盘可选择下方标签链接。',
              interaction === 'drag' ? t('拖动旋转') : t('跟随鼠标旋转'),
            )
          "
        />
        <div
          ref="source"
          class="sphere-source"
          :class="{ 'source-hidden': ready }"
          :aria-label="t('题目标签')"
        >
          <a
            v-for="([tag, count], index) in sphereTags"
            :key="tag"
            :href="'/problems?tag=' + encodeURIComponent(tag)"
            :style="{ color: colors[index % colors.length] }"
            :data-weight="count"
            @click.prevent="emit('select', tag)"
            >{{ tag }}</a
          >
        </div>
      </template>
      <div v-else class="sphere-list" :aria-label="t('题目标签')">
        <a
          v-for="([tag], index) in sortedTags"
          :key="tag"
          :href="'/problems?tag=' + encodeURIComponent(tag)"
          :style="{ color: colors[index % colors.length] }"
          @click.prevent="emit('select', tag)"
          >{{ tag }}</a
        >
      </div>
      <p v-if="!sortedTags.length" class="sphere-empty">{{ t('暂无题目标签') }}</p>
    </div>
    <div v-if="sortedTags.length" class="sphere-controls">
      <div class="sphere-control-buttons">
        <button
          :aria-pressed="viewMode === 'list'"
          @click="viewMode = viewMode === 'sphere' ? 'list' : 'sphere'"
        >
          {{ viewMode === 'sphere' ? t('列表视图') : t('3D 球视图') }}
        </button>
        <template v-if="viewMode === 'sphere' && ready">
          <button
            :aria-pressed="interaction === 'drag'"
            :aria-label="t('切换标签球交互方式')"
            @click="interaction = interaction === 'follow' ? 'drag' : 'follow'"
          >
            {{ interaction === 'follow' ? t('鼠标跟随') : t('拖动旋转') }}
          </button>
          <button :aria-pressed="rotationEnabled" @click="rotationEnabled = !rotationEnabled">
            {{ rotationEnabled ? t('暂停旋转') : t('开始旋转') }}
          </button>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tag-sphere-stage {
  position: relative;
  width: 100%;
  height: 370px;
}
.sphere-canvas {
  width: 100%;
  height: 370px;
  display: block;
  touch-action: none;
  user-select: none;
}
.sphere-canvas.draggable {
  cursor: grab;
}
.sphere-canvas.draggable:active {
  cursor: grabbing;
}
.sphere-source,
.sphere-list {
  display: flex;
  align-content: flex-start;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  height: 100%;
  padding: 12px 6px;
  overflow-y: auto;
}
.sphere-source a,
.sphere-list a {
  padding: 5px 12px;
  background: var(--accent-bg);
  border: 1px solid var(--accent-border, #dceaf9);
  border-radius: 999px;
  font-size: 13px;
  line-height: 1.4;
  text-decoration: none;
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease;
}
.sphere-list a:hover {
  border-color: var(--blue);
}
.sphere-source.source-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
}
.sphere-source.source-hidden:focus-within {
  inset: 0;
  width: 100%;
  height: 100%;
  padding: 12px 6px;
  clip-path: none;
  overflow: auto;
  background: var(--surface);
}
.sphere-source a:focus-visible,
.sphere-list a:focus-visible {
  outline: 2px solid #409eff;
  outline-offset: 2px;
}
.sphere-empty {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  color: var(--muted);
  font-size: 14px;
}
.sphere-controls {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px 12px;
  color: var(--muted);
  font-size: 11px;
  padding-top: 10px;
}
.sphere-control-buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.sphere-controls button {
  color: #629edb;
  background: var(--accent-bg);
  border: 1px solid var(--accent-border, #e6f0fb);
  border-radius: 6px;
  padding: 5px 10px;
  font-size: 11px;
  cursor: pointer;
}
.sphere-controls button:focus-visible {
  outline: 2px solid #90c2fb;
  outline-offset: 2px;
}
</style>
