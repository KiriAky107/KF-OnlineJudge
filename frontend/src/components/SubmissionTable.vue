<script setup lang="ts">
import AccountName from './AccountName.vue'
import { t } from '../i18n'
import type { SubmissionRow } from '../lib/submissionTable'
import VerdictTag from './VerdictTag.vue'
defineProps<{ items: SubmissionRow[]; compact?: boolean }>()
</script>
<template>
  <el-table :data="items" stripe :empty-text="t('暂无符合条件的评测记录')"
    ><el-table-column :label="t('提交编号')" width="100"
      ><template #default="{ row }"
        ><RouterLink class="table-link mono" :to="'/submissions/' + row.id"
          >#{{ row.id }}</RouterLink
        ></template
      ></el-table-column
    ><el-table-column :label="t('题目')" min-width="180"
      ><template #default="{ row }"
        ><RouterLink class="table-link" :to="'/problems/' + row.problemId">{{
          row.problemTitle
        }}</RouterLink></template
      ></el-table-column
    ><el-table-column v-if="!compact" :label="t('用户')" min-width="120"
      ><template #default="{ row }"
        ><AccountName :username="row.username" /></template></el-table-column
    ><el-table-column :label="t('结果')" min-width="150"
      ><template #default="{ row }"><VerdictTag :value="row.verdict" /></template></el-table-column
    ><el-table-column :label="t('语言')" prop="language" width="90" /><el-table-column
      v-if="!compact"
      :label="t('用时')"
      width="90"
      align="right"
      ><template #default="{ row }">{{
        row.time === null ? '—' : row.time + ' ms'
      }}</template></el-table-column
    ><el-table-column v-if="!compact" :label="t('内存')" width="100" align="right"
      ><template #default="{ row }">{{
        row.memory === null ? '—' : row.memory + ' KiB'
      }}</template></el-table-column
    ><el-table-column :label="t('提交时间')" prop="created" min-width="175"
  /></el-table>
</template>
