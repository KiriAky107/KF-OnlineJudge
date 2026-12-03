<script setup lang="ts">
import { locale, setLocale } from '../i18n'
</script>

<template>
  <button
    class="locale-toggle"
    type="button"
    :aria-label="locale === 'zh-CN' ? 'Switch to English' : '切换为中文'"
    @click="setLocale(locale === 'zh-CN' ? 'en-US' : 'zh-CN')"
  >
    <span lang="zh-CN" :class="{ selected: locale === 'zh-CN' }">中文</span>
    <span aria-hidden="true">/</span>
    <span lang="en-US" :class="{ selected: locale === 'en-US' }">EN</span>
  </button>
</template>

<style scoped>
.locale-toggle {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 0.22rem;
  padding: 0.35rem 0.5rem;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface);
  color: var(--secondary-ink);
  cursor: pointer;
  font: inherit;
  font-size: 0.8rem;
  white-space: nowrap;
}
.selected {
  color: var(--accent-ink);
  font-weight: 700;
}
</style>
