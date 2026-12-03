<script setup lang="ts">
import { kindNames, type DiscussionKind, type DiscussionSort } from '../api/community'
import { t } from '../i18n'
import DiscussionSortButtons from './DiscussionSortButtons.vue'

const kind = defineModel<DiscussionKind | ''>('kind', { required: true })
const sort = defineModel<DiscussionSort>('sort', { required: true })
</script>

<template>
  <el-button-group role="group" :aria-label="t('帖子分类')">
    <el-button
      :type="kind === '' ? 'primary' : 'default'"
      :aria-pressed="kind === ''"
      @click="kind = ''"
      >{{ t('全部') }}</el-button
    >
    <el-button
      v-for="(label, value) in kindNames"
      :key="value"
      :type="kind === value ? 'primary' : 'default'"
      :aria-pressed="kind === value"
      @click="kind = value"
      >{{ label }}</el-button
    >
  </el-button-group>
  <DiscussionSortButtons v-model="sort" :label="t('帖子排序')" />
</template>
