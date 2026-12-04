<script setup lang="ts">
import { t } from '../i18n'
import { computed, onBeforeUnmount, onMounted, ref, watchEffect } from 'vue'
import { carouselImageSrc } from '../api/carousel'
import type { components } from '../api/generated/schema'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  slides: components['schemas']['CarouselSlide'][]
}>()
const index = ref(0)
const slide = computed(() => props.slides[index.value])
function slideTitle(slide: components['schemas']['CarouselSlide']) {
  if (slide.image_url === '/images/home-banner.svg' && slide.title === '练习中心')
    return t('练习中心')
  if (slide.image_url === '/images/algorithm-atlas.svg' && slide.title === '算法星图')
    return t('算法星图')
  return slide.title
}
function slideSubtitle(slide: components['schemas']['CarouselSlide']) {
  if (slide.image_url === '/images/home-banner.svg' && slide.subtitle === '每天一道题，稳步提升。')
    return t('每天一道题，稳步提升。')
  if (
    slide.image_url === '/images/algorithm-atlas.svg' &&
    slide.subtitle === '探索算法，发现新的解法。'
  )
    return t('探索算法，发现新的解法。')
  return slide.subtitle
}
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
        :src="carouselImageSrc(slide.image_url)"
        alt=""
        referrerpolicy="no-referrer"
      />
    </Transition>
    <div class="slide-copy">
      <h1>{{ slide ? slideTitle(slide) : t('练习中心') }}</h1>
      <p v-if="slide?.subtitle">{{ slideSubtitle(slide) }}</p>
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
          :aria-label="t('第 {0} 张，{1}', i + 1, slideTitle(item))"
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
  min-height: clamp(370px, 32vw, 460px);
  padding: 40px clamp(76px, 8vw, 144px) 64px;
  grid-template-columns: minmax(0, 1fr);
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 20px;
  background: #132946;
  color: #fff;
}
.carousel.compact {
  min-height: 160px;
  padding-block: 32px;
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
  background: linear-gradient(90deg, #0b1d36ed, #0b1d36cc 34%, #0b1d3620 62%, transparent 78%);
}
.slide-copy {
  max-width: min(34rem, 55%);
  overflow-wrap: anywhere;
}
h1 {
  margin: 0;
  font-size: clamp(32px, 4.5vw, 68px);
  line-height: 1.17;
  letter-spacing: -0.035em;
  color: inherit;
}
p {
  margin: 0.7em 0 0;
  color: #d8e9ff;
  font-size: clamp(14px, 1.35vw, 19px);
}
.arrow,
.controls {
  position: absolute;
  border: 0;
  color: white;
  background: #0a192bdb;
  border-radius: 99px;
}
.arrow {
  top: 50%;
  transform: translateY(-50%);
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
}
.arrow:hover,
.controls button:hover {
  background: #284867;
}
.prev {
  left: 16px;
}
.prev .el-icon {
  transform: rotate(180deg);
}
.next {
  right: 16px;
}
.controls {
  bottom: 14px;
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
  height: 32px;
  min-width: 28px;
  border-radius: 99px;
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
  .slide-image {
    object-position: 77% center;
  }
  .carousel {
    min-height: clamp(310px, 85vw, 400px);
    align-items: end;
    padding: 28px 24px 65px;
  }
  .carousel.compact {
    padding-inline: 22px;
  }
  .carousel::before {
    background: linear-gradient(0deg, #0b1d36 3%, #0b1d36ed 23%, #0b1d3640 62%, transparent);
  }
  .slide-copy {
    max-width: 100%;
  }
  .arrow {
    top: 42%;
    width: 32px;
    height: 36px;
  }
  .prev {
    left: 6px;
  }
  .next {
    right: 6px;
  }
}
</style>
