<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, unwrap } from '../api/transport'
import { newRequestId } from '../lib/requestCrypto'
type Slide = components['schemas']['AdminSlide']
const rows = ref<Slide[]>([])
const draft = ref<Slide>()
const busy = ref(false)
const error = ref('')
const status = useFeedback()
const controller = new AbortController()
const { signal } = controller
async function load() {
  rows.value = unwrap(await api.GET('/api/v1/admin/carousel', { signal }))
}
async function perform(action: () => Promise<void>) {
  busy.value = true
  error.value = status.value = ''
  try {
    await action()
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
function edit(row?: Slide) {
  draft.value = row
    ? { ...row }
    : { id: newRequestId(), title: '', image_url: '', position: 0, visible: true }
  status.value = error.value = ''
}
function save({ id, ...body }: Slide) {
  return perform(async () => {
    assertResponse(
      await api.PUT('/api/v1/admin/carousel/{slide_id}', {
        params: { path: { slide_id: id } },
        headers: csrfHeaders(),
        body,
        signal,
      }),
    )
    draft.value = undefined
    await load()
    status.value = () => t('轮播图已保存。')
  })
}
onMounted(() => perform(load))
onBeforeUnmount(() => controller.abort())
</script>
<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ t('首页轮播图') }}</h1>
      <p>{{ t('按序号从小到大展示已公开的图片。') }}</p>
    </header>
    <section class="admin-real-panel" :aria-label="t('轮播图管理')">
      <div class="admin-actions">
        <h2>{{ t('轮播列表') }}</h2>
        <button v-if="!draft" class="admin-primary" :disabled="busy" @click="edit()">
          {{ t('新增轮播图') }}
        </button>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-if="status" role="status">{{ status }}</p>
      <form v-if="draft" class="slide-form" @submit.prevent="save(draft)">
        <label>{{ t('标题') }}<input v-model.trim="draft.title" maxlength="80" required /></label>
        <label
          >{{ t('图片地址')
          }}<input
            v-model.trim="draft.image_url"
            :placeholder="t('站内路径 /images/… 或 HTTPS 图片网址')"
            maxlength="2048"
            required
        /></label>
        <label
          >{{ t('排序序号')
          }}<input v-model.number="draft.position" type="number" min="0" max="2147483647" required
        /></label>
        <label><input v-model="draft.visible" type="checkbox" /> {{ t('在首页展示') }}</label>
        <div class="admin-actions">
          <button class="admin-primary" :disabled="busy">{{ t('保存轮播图') }}</button
          ><button type="button" :disabled="busy" @click="draft = undefined">
            {{ t('取消') }}
          </button>
        </div>
      </form>
      <div class="admin-table-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ t('序号') }}</th>
              <th>{{ t('图片') }}</th>
              <th>{{ t('标题') }}</th>
              <th>{{ t('状态') }}</th>
              <th>{{ t('操作') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td>{{ row.position }}</td>
              <td><img :src="row.image_url" alt="" referrerpolicy="no-referrer" /></td>
              <td>{{ row.title }}</td>
              <td>
                <span class="admin-status" :class="{ 'is-positive': row.visible }">{{
                  row.visible ? t('已公开') : t('已隐藏')
                }}</span>
              </td>
              <td>
                <div class="admin-actions">
                  <button :disabled="busy || !!draft" @click="edit(row)">{{ t('编辑') }}</button
                  ><button
                    :disabled="busy || !!draft"
                    @click="save({ ...row, visible: !row.visible })"
                  >
                    {{ row.visible ? t('隐藏') : t('公开') }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
<style scoped>
.slide-form {
  display: grid;
  gap: 12px;
  padding: 16px;
  background: var(--surface-soft);
  border-radius: 8px;
}
.slide-form label {
  display: grid;
  gap: 4px;
}
.slide-form label:has([type='checkbox']) {
  display: flex;
  align-items: center;
}
td img {
  width: 96px;
  aspect-ratio: 3;
  object-fit: cover;
  border-radius: 4px;
  vertical-align: middle;
}
</style>
