<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { displayTime } from '../lib/presentation'
import AccountAvatar from './AccountAvatar.vue'

const props = defineProps<{ contestKey: string; confirmed: boolean }>()
const limit = 20
const page = ref(1)
const roster = ref<components['schemas']['ContestRegistrations']>()
const loading = ref(true)
const error = useFeedback()

watch(
  () => props.confirmed,
  () => {
    page.value = 1
  },
)

watch(
  [page, () => props.confirmed],
  async (_, __, cleanup) => {
    const request = new AbortController()
    const { signal } = request
    cleanup(() => request.abort())
    loading.value = true
    error.value = ''
    try {
      const result = unwrap(
        await api.GET('/api/v1/contests/{key}/registrations', {
          params: {
            path: { key: props.contestKey },
            query: { offset: (page.value - 1) * limit, limit },
          },
          signal,
        }),
      )
      if (!signal.aborted) roster.value = result
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    } finally {
      if (!signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)
</script>

<template>
  <p v-if="loading" role="status">{{ t('正在读取报名名单…') }}</p>
  <p v-else-if="error" role="alert">{{ error }}</p>
  <template v-else-if="roster">
    <p role="status">{{ t('共 {0} 人报名', roster.total) }}</p>
    <el-table v-if="roster.total" :data="roster.items">
      <el-table-column :label="t('账号')" min-width="170">
        <template #default="{ row }">
          <div class="entrant">
            <AccountAvatar
              :username="row.username"
              :nickname="row.nickname"
              :avatar-id="row.avatar_id"
            />
            <div>
              <strong>{{ row.nickname || row.username }}</strong>
              <small v-if="row.nickname">@{{ row.username }}</small>
              <el-tag v-if="row.temporary" size="small" effect="plain">{{ t('临时赛号') }}</el-tag>
            </div>
          </div>
        </template>
      </el-table-column>
      <el-table-column :label="t('报名时间')" min-width="144">
        <template #default="{ row }">
          <time v-if="row.registered_at" :datetime="row.registered_at">{{
            displayTime(row.registered_at)
          }}</time>
          <span v-else>—</span>
        </template>
      </el-table-column>
    </el-table>
    <div v-if="roster.total > limit" class="roster-pagination">
      <el-button :disabled="page === 1" @click="page--">{{ t('上一页') }}</el-button>
      <el-button :disabled="page * limit >= roster.total" @click="page++">{{
        t('下一页')
      }}</el-button>
    </div>
  </template>
</template>

<style scoped>
.entrant,
.roster-pagination {
  display: flex;
  align-items: center;
  gap: 0.65rem;
}
.entrant small {
  display: block;
}
.entrant .el-tag {
  margin-inline-start: 0.45rem;
}
.roster-pagination {
  margin-top: 1rem;
}
</style>
