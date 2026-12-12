<script setup lang="ts">
import { ref } from 'vue'
import { t } from '../i18n'
import { useContestPage } from '../composables/useContestPage'

defineProps<{ disabled?: boolean }>()
const contest = defineModel<string>({ required: true })
const page = ref(1)
const search = ref('')
function find(value: string) {
  search.value = value.trim()
  page.value = 1
}
const { contests, loading, error, total, refresh } = useContestPage(() => ({
  search: search.value || undefined,
  page: page.value,
}))
</script>
<template>
  <el-select
    v-model="contest"
    clearable
    filterable
    remote
    allow-create
    :value-on-clear="''"
    :remote-method="find"
    :loading="loading"
    :disabled="disabled"
    :aria-label="t('比赛')"
    :placeholder="t('选择比赛或输入比赛编号')"
  >
    <el-option
      v-for="item in contests"
      :key="item.key"
      :value="item.key"
      :label="item.title + ' · ' + item.key"
    />
    <template #footer>
      <div v-if="error" role="alert">
        {{ error }} <el-button @click="refresh">{{ t('重试') }}</el-button>
      </div>
      <div v-else-if="page > 1 || total > 20" class="pagination-row">
        <el-button size="small" :disabled="loading || page === 1" @click="page--">{{
          t('上一页')
        }}</el-button>
        {{ t('第 {0} 页', page) }}
        <el-button size="small" :disabled="loading || page * 20 >= total" @click="page++">{{
          t('下一页')
        }}</el-button>
      </div>
    </template>
  </el-select>
</template>
