<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import AccountName from '../components/AccountName.vue'
import { ref, watch } from 'vue'
import type { components } from '../api/generated/schema'
import { getRankings } from '../api/rankings'
import { errorText } from '../api/transport'
import DiscussionPager from '../components/DiscussionPager.vue'
import PageHeading from '../components/PageHeading.vue'
import UiIcon from '../components/UiIcon.vue'

const search = ref('')
const order = ref<'solved' | 'rating'>('solved')
const offset = ref(0)
const page = ref<components['schemas']['RankingPage']>()
const error = useFeedback()

watch(
  [order, search],
  () => {
    offset.value = 0
  },
  { flush: 'sync' },
)
watch(
  [order, search, offset],
  ([order, search, offset], previous, cleanup) => {
    const controller = new AbortController()
    page.value = undefined
    error.value = ''
    async function load() {
      try {
        const result = await getRankings(
          { order, search: search.trim(), offset, limit: 20 },
          controller.signal,
        )
        if (!controller.signal.aborted) page.value = result
      } catch (cause) {
        if (!controller.signal.aborted) error.value = () => errorText(cause)
      }
    }
    const timer = setTimeout(load, previous.length && search !== previous[1] ? 200 : 0)
    cleanup(() => {
      clearTimeout(timer)
      controller.abort()
    })
  },
  { immediate: true },
)
</script>
<template>
  <PageHeading :title="t('总排名')" />
  <section class="panel panel-body" :aria-label="t('排行榜')">
    <div class="filters">
      <el-radio-group v-model="order" :aria-label="t('榜单排序')">
        <el-radio-button value="solved">{{ t('过题数') }}</el-radio-button>
        <el-radio-button value="rating">{{ t('竞赛积分') }}</el-radio-button>
      </el-radio-group>
      <el-input
        v-model="search"
        :placeholder="t('搜索用户')"
        :aria-label="t('搜索排名用户')"
        :maxlength="24"
        clearable
      >
        <template #prefix><UiIcon name="search" /></template>
      </el-input>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!page" role="status">{{ t('正在读取排名…') }}</p>
    <template v-else>
      <el-table :data="page.items" stripe :empty-text="t('没有找到用户')">
        <el-table-column :label="t('排名')" width="80" align="center">
          <template #default="{ row }"
            ><span class="number-medal" :class="'top-' + row.rank">{{ row.rank }}</span></template
          >
        </el-table-column>
        <el-table-column :label="t('用户')" min-width="160">
          <template #default="{ row }">
            <RouterLink :to="'/users/' + row.username" class="user-inline table-link">
              <AccountAvatar
                :username="row.username"
                :nickname="row.nickname"
                :avatar-id="row.avatar_id"
              /><AccountName :username="row.username" :nickname="row.nickname" />
            </RouterLink>
          </template>
        </el-table-column>
        <el-table-column :label="t('通过题目')" prop="solved" width="110" align="right" />
        <el-table-column :label="t('总提交')" prop="submissions" width="100" align="right" />
        <el-table-column :label="t('竞赛积分')" width="110" align="right">
          <template #default="{ row }">{{ row.rating ?? t('未定级') }}</template>
        </el-table-column>
      </el-table>
      <DiscussionPager :offset="offset" :next="page.next_offset" @change="offset = $event" />
    </template>
  </section>
</template>

<style scoped>
.avatar {
  color: var(--secondary-ink);
  background: var(--accent-bg);
}
</style>
