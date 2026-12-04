<script setup lang="ts">
import { ElMessageBox } from 'element-plus'
import { onBeforeUnmount, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { displayTime } from '../lib/presentation'
import { trainingDifficultyLabels } from '../lib/trainingSetChat'

type Row = components['schemas']['ManagedTrainingSummary']
const page = ref<components['schemas']['ManagedTrainingPage']>()
const offset = ref(0)
const pending = ref('')
const loading = ref(false)
const error = useFeedback()
const request = new AbortController()

async function load(at = 0) {
  loading.value = true
  error.value = ''
  const { signal } = request
  try {
    const result = unwrap(
      await api.GET('/api/v1/admin/official-trainings', {
        params: { query: { offset: at } },
        signal,
      }),
    )
    if (signal.aborted) return
    if (!result.items.length && at > 0) {
      await load(at - 50)
      return
    }
    page.value = result
    offset.value = at
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

async function change(row: Row, remove = false) {
  if (pending.value || loading.value) return
  pending.value = row.id
  const { signal } = request
  try {
    if (remove) {
      const confirmed = await ElMessageBox.confirm(
        t('确认删除官方训练集「{0}」？', row.title),
        t('删除训练集'),
        {
          type: 'warning',
          confirmButtonText: t('删除训练集'),
          cancelButtonText: t('取消'),
        },
      ).then(
        () => true,
        () => false,
      )
      if (!confirmed || signal.aborted) return
    }
    const options = { headers: csrfHeaders(), params: { path: { training_id: row.id } }, signal }
    assertResponse(
      remove
        ? await api.DELETE('/api/v1/admin/official-trainings/{training_id}', options)
        : await api.PATCH('/api/v1/admin/official-trainings/{training_id}', {
            ...options,
            body: { published: !row.published },
          }),
    )
    await load(offset.value)
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) pending.value = ''
  }
}

void load()
onBeforeUnmount(() => request.abort())
</script>

<template>
  <PageHeading :title="t('官方训练集')">
    <RouterLink class="el-button el-button--primary" to="/trainings/new">{{
      t('新建官方训练集')
    }}</RouterLink>
  </PageHeading>
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-if="loading" role="status">{{ t('正在读取训练集…') }}</p>
  <section class="admin-real-panel" :aria-label="t('官方训练集')">
    <div
      v-if="page?.items.length"
      class="admin-table-scroll"
      role="region"
      :aria-label="t('官方训练集')"
      tabindex="0"
    >
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('标题') }}</th>
            <th scope="col">{{ t('分类') }}</th>
            <th scope="col">{{ t('难度') }}</th>
            <th scope="col">{{ t('题数') }}</th>
            <th scope="col">{{ t('状态') }}</th>
            <th scope="col">{{ t('更新时间') }}</th>
            <th scope="col">{{ t('操作') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in page.items" :key="row.id">
            <th scope="row">{{ row.title }}</th>
            <td>{{ row.category || '—' }}</td>
            <td>{{ row.difficulty ? trainingDifficultyLabels[row.difficulty] : '—' }}</td>
            <td>{{ row.item_count }}</td>
            <td>
              <el-tag :type="row.published ? 'success' : 'info'">{{
                row.published ? t('已发布') : t('未发布')
              }}</el-tag>
            </td>
            <td>
              <time :datetime="row.updated_at">{{ displayTime(row.updated_at) }}</time>
            </td>
            <td class="training-actions">
              <RouterLink :to="'/trainings/' + row.id">{{ t('编辑') }}</RouterLink>
              <el-button link type="primary" :disabled="!!pending" @click="change(row)">
                {{ row.published ? t('下架训练集') : t('发布') }}
              </el-button>
              <el-button link type="danger" :disabled="!!pending" @click="change(row, true)">
                {{ t('删除训练集') }}
              </el-button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="!loading && !error" class="muted">{{ t('暂无官方训练。') }}</p>
    <div v-if="offset || page?.next_offset != null" class="panel-body">
      <el-button :disabled="!offset || loading || !!pending" @click="load(offset - 50)">{{
        t('上一页')
      }}</el-button>
      <el-button
        :disabled="page?.next_offset == null || loading || !!pending"
        @click="load(page?.next_offset ?? 0)"
        >{{ t('下一页') }}</el-button
      >
    </div>
  </section>
</template>

<style scoped>
.training-actions {
  white-space: nowrap;
}
.training-actions a {
  margin-inline-end: 10px;
}
</style>
