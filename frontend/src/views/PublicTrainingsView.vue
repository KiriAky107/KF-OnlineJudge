<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import AccountName from '../components/AccountName.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import TrainingNavigation from '../components/TrainingNavigation.vue'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { displayTime } from '../lib/presentation'

const pageSize = 20
const draft = ref('')
const filters = ref({ search: '', offset: 0 })
const page = ref<components['schemas']['PublicTrainingPage']>()
const error = useFeedback()

function search() {
  filters.value = { search: draft.value.trim(), offset: 0 }
}

function changePage(offset: number) {
  filters.value = { ...filters.value, offset }
}

watch(
  filters,
  async (query, _, cleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    cleanup(() => controller.abort())
    page.value = undefined
    error.value = ''
    try {
      const result = unwrap(
        await api.GET('/api/v1/learning/public-plans', {
          params: { query: { ...query, limit: pageSize } },
          signal,
        }),
      )
      if (!signal.aborted) page.value = result
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    }
  },
  { immediate: true },
)
</script>

<template>
  <PageHeading :title="t('训练集')" />
  <TrainingNavigation section="public" />
  <PanelCard :title="t('公开训练集')" icon="trainings">
    <form class="filters" @submit.prevent="search">
      <el-input
        v-model="draft"
        clearable
        maxlength="120"
        :aria-label="t('搜索公开训练集')"
        :placeholder="t('按训练名称或作者搜索')"
        @clear="search"
      />
      <el-button native-type="submit">{{ t('搜索') }}</el-button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!page" role="status">{{ t('正在加载训练集…') }}</p>
    <el-empty v-else-if="!page.items.length" :description="t('没有匹配的训练集')" />
    <div v-else class="training-table">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('训练名称') }}</th>
            <th scope="col">{{ t('作者') }}</th>
            <th scope="col">{{ t('题数') }}</th>
            <th scope="col">{{ t('创建时间') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="plan in page.items" :key="plan.id">
            <th scope="row">
              <RouterLink :to="{ name: 'public-training-detail', params: { id: plan.id } }">
                {{ plan.title }}
              </RouterLink>
            </th>
            <td>
              <AccountName :username="plan.author_username" :nickname="plan.author_nickname" />
            </td>
            <td>{{ plan.item_count }}</td>
            <td>
              <time :datetime="plan.created_at">{{ displayTime(plan.created_at) }}</time>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="filters.offset || page?.next_offset != null" class="public-training-pager">
      <el-button
        :disabled="!page || !filters.offset"
        @click="changePage(filters.offset - pageSize)"
      >
        {{ t('上一页') }}
      </el-button>
      <el-button
        :disabled="page?.next_offset == null"
        @click="page?.next_offset != null && changePage(page.next_offset)"
      >
        {{ t('下一页') }}
      </el-button>
    </div>
  </PanelCard>
</template>

<style scoped>
.filters .el-input {
  max-width: 26rem;
}
.public-training-pager {
  display: flex;
  justify-content: flex-end;
  margin-block-start: 0.75rem;
}
</style>
