<script setup lang="ts">
import { t } from '../i18n'
import type { components } from '../api/generated/schema'
import { difficultyLabels, passRate } from '../lib/presentation'
import DifficultyTag from './DifficultyTag.vue'

type Problem = components['schemas']['CatalogProblem']
defineProps<{ items: Problem[] }>()
</script>
<template>
  <el-table :data="items" stripe :empty-text="t('暂无公开题目')">
    <el-table-column prop="slug" :label="t('题号')" min-width="100" />
    <el-table-column :label="t('题目')" min-width="155">
      <template #default="{ row }">
        <RouterLink class="table-link" :to="'/problems/' + encodeURIComponent(row.slug)">{{
          row.title
        }}</RouterLink>
      </template>
    </el-table-column>
    <el-table-column :label="t('难度')" min-width="96">
      <template #default="{ row }">
        <DifficultyTag
          v-if="row.difficulty"
          :value="difficultyLabels[row.difficulty as keyof typeof difficultyLabels]"
          :level="row.difficulty_level"
        />
        <span v-else class="muted">{{ t('未标注') }}</span>
      </template>
    </el-table-column>
    <el-table-column :label="t('通过率')" width="92" align="right">
      <template #default="{ row }">
        <span class="tabular">{{
          row.judged_submissions
            ? passRate(row.accepted_submissions, row.judged_submissions).toFixed(1) + '%'
            : t('暂无评测')
        }}</span>
      </template>
    </el-table-column>
  </el-table>
</template>
