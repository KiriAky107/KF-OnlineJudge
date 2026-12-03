<script setup lang="ts">
import { t } from '../i18n'
import { computed, onBeforeUnmount, onMounted, ref, watchEffect } from 'vue'
import type { components } from '../api/generated/schema'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  slides: components['schemas']['CarouselSlide'][]
  overview?: components['schemas']['CatalogOverview']
}>()
const index = ref(0)
const slide = computed(() => props.slides[index.value])
const hovering = ref(false)
const focused = ref(false)
const paused = ref(false)
const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
const reduced = ref(motion.matches)
const syncMotion = () => {
  reduced.value = motion.matches
}
function onFocusOut(event: FocusEvent) {
  focused.value = (event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)
}
function step(by: number) {
  index.value = (index.value + by + props.slides.length) % props.slides.length
}
onMounted(() => motion.addEventListener('change', syncMotion))
onBeforeUnmount(() => motion.removeEventListener('change', syncMotion))
watchEffect((cleanup) => {
  if (props.slides.length < 2 || hovering.value || focused.value || paused.value || reduced.value)
    return
  const timer = window.setInterval(() => step(1), 6500)
  cleanup(() => window.clearInterval(timer))
})
</script>

<template>
  <header
    class="carousel"
    :class="{ compact: !slide }"
    :aria-label="t('首页推荐')"
    @mouseenter="hovering = true"
    @mouseleave="hovering = false"
    @focusin="focused = true"
    @focusout="onFocusOut"
  >
    <Transition name="slide-fade">
      <img
        v-if="slide"
        :key="slide.id"
        class="slide-image"
        :src="slide.image_url"
        alt=""
        referrerpolicy="no-referrer"
      />
    </Transition>
    <div class="slide-copy">
      <span class="eyebrow">KF ONLINE JUDGE <b>/</b> PRACTICE</span>
      <h1>{{ slide?.title ?? t('练习中心') }}</h1>
      <p v-if="overview">
        {{
          t(
            '{0} 道公开题目 · {1} 个标签',
            overview.problem_count,
            Object.keys(overview.tag_counts).length,
          )
        }}
      </p>
      <div class="links">
        <RouterLink class="el-button el-button--primary" to="/problems"
          >{{ t('开始解题') }} <UiIcon name="arrow"
        /></RouterLink>
        <RouterLink to="/trainings">{{ t('浏览训练题单') }} <UiIcon name="arrow" /></RouterLink>
      </div>
    </div>
    <template v-if="slides.length > 1">
      <button class="arrow prev" :aria-label="t('上一张')" @click="step(-1)">
        <UiIcon name="arrow" />
      </button>
      <button class="arrow next" :aria-label="t('下一张')" @click="step(1)">
        <UiIcon name="arrow" />
      </button>
      <div class="controls">
        <button
          v-for="(item, i) in slides"
          :key="item.id"
          class="dot"
          :aria-label="t('第 {0} 张，{1}', i + 1, item.title)"
          :aria-current="i === index ? 'true' : undefined"
          @click="index = i"
        >
          <span />
        </button>
        <button
          v-if="!reduced"
          class="pause"
          :aria-label="paused ? t('继续自动轮换') : t('暂停自动轮换')"
          @click="paused = !paused"
        >
          {{ paused ? '▶' : 'Ⅱ' }}
        </button>
      </div>
    </template>
  </header>
</template>

<style scoped>
.carousel {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  display: grid;
  align-items: center;
  min-height: clamp(278px, 29vw, 414px);
  padding: 44px clamp(54px, 7vw, 108px);
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: #edf6ff;
  color: #203952;
}
.carousel.compact {
  min-height: 160px;
}
.slide-image,
.carousel::before {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.slide-image {
  z-index: -2;
  object-fit: cover;
  object-position: center;
}
.carousel::before {
  content: '';
  z-index: -1;
  background: linear-gradient(90deg, #eff7fdf7, #eff7fdd9 33%, transparent 82%);
}
.slide-copy {
  max-width: min(38rem, 80%);
  overflow-wrap: anywhere;
}
.eyebrow {
  font: 600 11px/1.6 monospace;
  letter-spacing: 0.15em;
}
.eyebrow b {
  color: #719eaf;
  padding: 0 0.35em;
}
h1 {
  margin: 12px 0 4px;
  font-size: clamp(28px, 3.5vw, 52px);
  line-height: 1.17;
  color: inherit;
}
p {
  margin: 0.55em 0;
}
.links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  margin-top: 20px;
}
.links > a:last-child {
  color: #254863;
}
.arrow,
.controls {
  position: absolute;
  border: 0;
  color: white;
  background: #243f56bb;
  border-radius: 99px;
}
.arrow {
  top: 50%;
  transform: translateY(-50%);
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
}
.prev {
  left: 12px;
}
.prev .el-icon {
  transform: rotate(180deg);
}
.next {
  right: 12px;
}
.controls {
  bottom: 10px;
  left: 50%;
  transform: translateX(-50%);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: center;
  max-width: 90%;
  width: max-content;
  padding: 0 8px;
}
.controls button {
  color: inherit;
  border: none;
  background: transparent;
  height: 28px;
  min-width: 24px;
}
.dot span {
  display: block;
  margin: auto;
  width: 7px;
  height: 7px;
  border-radius: 9px;
  background: #ffffff99;
}
.dot[aria-current] span {
  width: 18px;
  background: white;
}
.slide-fade-enter-active,
.slide-fade-leave-active {
  transition: opacity 0.35s ease;
}
.slide-fade-enter-from,
.slide-fade-leave-to {
  opacity: 0;
}
@media (prefers-reduced-motion: reduce) {
  .slide-fade-enter-active,
  .slide-fade-leave-active {
    transition: none;
  }
}
@media (max-width: 600px) {
  .slide-copy {
    max-width: 100%;
  }
  .slide-image {
    object-position: 62% center;
  }
  .carousel {
    padding-inline: 44px;
  }
  .arrow {
    width: 26px;
    height: 32px;
  }
  .prev {
    left: 6px;
  }
  .next {
    right: 6px;
  }
}
</style>
