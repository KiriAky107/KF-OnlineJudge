<script setup lang="ts">
import RequestState from '../components/RequestState.vue'
import HistoryPager from '../components/HistoryPager.vue'

import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'

const offset = ref(0)
const query = ref('')
const teams = ref<components['schemas']['TeamPage']>()
const loading = ref(false)
const error = useFeedback()
let request = new AbortController()

let applied = ''
async function search(start = 0) {
  if (!start) applied = query.value.trim()
  request.abort()
  request = new AbortController()
  const { signal } = request
  loading.value = true
  error.value = ''
  try {
    const page = unwrap(
      await api.GET('/api/v1/teams', {
        params: { query: { search: applied, offset: start } },
        signal,
      }),
    )
    if (!signal.aborted) {
      teams.value = page
      offset.value = start
    }
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

onMounted(search)
onBeforeUnmount(() => request.abort())
</script>

<template>
  <PageHeading :title="t('团队')">
    <RouterLink to="/teams/create" class="el-button el-button--primary">{{
      t('创建团队')
    }}</RouterLink>
  </PageHeading>
  <form class="filters" @submit.prevent="search()">
    <el-input
      v-model="query"
      :placeholder="t('搜索团队名称')"
      :aria-label="t('搜索团队名称')"
      maxlength="30"
      clearable
      @clear="search()"
    />
    <el-button native-type="submit" :loading="loading">{{ t('搜索') }}</el-button>
  </form>
  <RequestState v-if="error" kind="error" :message="error" :retry="() => search(offset)" />
  <RequestState
    v-else-if="loading"
    :kind="teams ? 'refresh' : 'loading'"
    :message="t('正在读取团队…')"
  />
  <template v-if="teams">
    <div class="card-grid">
      <article v-for="team in teams.items" :key="team.id" class="panel team-card">
        <span class="team-logo" aria-hidden="true">{{
          Array.from(team.name).slice(0, 2).join('')
        }}</span>
        <div class="team-card-body">
          <h2>
            <RouterLink :to="{ name: 'team-detail', params: { id: team.id } }">
              {{ team.name }}
            </RouterLink>
          </h2>
          <p>{{ team.description }}</p>
          <span class="muted">{{ t('{0} 名成员', team.member_count) }}</span>
        </div>
      </article>
    </div>
    <el-empty
      v-if="!teams.items.length"
      :description="query.trim() ? t('没有匹配的团队') : t('暂无团队')"
    />
    <HistoryPager
      v-if="teams"
      :offset="offset"
      :more="teams.truncated"
      :busy="loading"
      @change="search()"
    />
  </template>
</template>

<style scoped>
.filters > .el-input {
  width: min(100%, 23rem);
}
.team-card-body {
  min-width: 0;
  flex: 1;
  overflow-wrap: anywhere;
}
.team-card-body p {
  white-space: pre-wrap;
}
</style>
