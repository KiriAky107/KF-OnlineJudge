<script setup lang="ts">
import { usePracticeInstance } from '../composables/usePracticeInstance'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import AccountName from '../components/AccountName.vue'
import DifficultyTag from '../components/DifficultyTag.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import TrainingNavigation from '../components/TrainingNavigation.vue'
import { useSession } from '../composables/useSession'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { showActionError } from '../lib/actionError'
import { displayTime } from '../lib/presentation'

const route = useRoute()
const router = useRouter()
const { user } = useSession()
const plan = ref<components['schemas']['PublicTrainingDetail']>()
const error = useFeedback()
const saving = ref(false)
const difficulties = computed(() => ({ easy: t('简单'), medium: t('中等'), hard: t('困难') }))
const canSave = computed(
  () => !!plan.value?.items.length && plan.value.items.every((item) => item.version_id),
)
let request: AbortController | undefined

watch(
  () => String(route.params.id),
  async (plan_id, _, cleanup) => {
    const controller = new AbortController()
    request = controller
    const { signal } = controller
    cleanup(() => controller.abort())
    plan.value = undefined
    error.value = ''
    saving.value = false
    try {
      const result = unwrap(
        await api.GET('/api/v1/learning/public-plans/{plan_id}', {
          params: { path: { plan_id } },
          signal,
        }),
      )
      if (!signal.aborted) plan.value = result
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    }
  },
  { immediate: true },
)

async function save() {
  if (!plan.value || !request || !user.value || saving.value || !canSave.value) return
  const { signal } = request
  const owner = user.value.id
  saving.value = true
  try {
    const result = unwrap(
      await api.POST('/api/v1/learning/public-plans/{plan_id}/save', {
        params: { path: { plan_id: plan.value.id } },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted && user.value?.id === owner) {
      await router.push({ name: 'training-detail', params: { id: result.id } })
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = false
  }
}
const instance = usePracticeInstance(() => plan.value?.id, true)
</script>

<template>
  <PageHeading :title="plan?.title ?? t('公开训练集')">
    <template v-if="plan && canSave">
      <RouterLink
        v-if="instance"
        class="el-button el-button--primary"
        :to="{ name: 'training-detail', params: { id: instance } }"
        >{{ t('继续训练') }}</RouterLink
      >
      <el-button v-else-if="user" type="primary" :loading="saving" @click="save">
        {{ t('保存到我的训练集') }}
      </el-button>
      <RouterLink
        v-else
        class="el-button el-button--primary"
        :to="{ path: '/login', query: { next: route.fullPath } }"
      >
        {{ t('登录后保存到我的训练集') }}
      </RouterLink>
    </template>
  </PageHeading>
  <TrainingNavigation section="public" />
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-else-if="!plan" role="status">{{ t('正在加载训练集…') }}</p>
  <PanelCard v-else :title="t('训练题单')" icon="problems">
    <p class="muted public-training-byline">
      <AccountName :username="plan.author_username" :nickname="plan.author_nickname" />
      <span>{{ t('{0} 道题', plan.item_count) }}</span>
      <time :datetime="plan.created_at">{{ displayTime(plan.created_at) }}</time>
    </p>
    <p v-if="!canSave" class="muted">{{ t('训练包含不可用的题目。') }}</p>
    <div class="training-table">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('题目') }}</th>
            <th scope="col">{{ t('难度') }}</th>
            <th scope="col">{{ t('标签') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in plan.items" :key="item.position">
            <th scope="row">
              <RouterLink
                v-if="item.version_id"
                :to="{ name: 'problem-workspace', params: { id: item.version_id } }"
              >
                {{ item.title }}
              </RouterLink>
              <span v-else class="muted">{{ t('题目暂不可用') }}</span>
            </th>
            <td><DifficultyTag v-if="item.difficulty" :value="difficulties[item.difficulty]" /></td>
            <td>
              <div v-if="item.tags?.length" class="tag-list">
                <span v-for="tag in item.tags" :key="tag" class="tag">{{ tag }}</span>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </PanelCard>
</template>

<style scoped>
.public-training-byline {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1rem;
}
</style>
