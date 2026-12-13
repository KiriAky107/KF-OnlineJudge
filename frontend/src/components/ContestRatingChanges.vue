<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import type { components } from '../api/generated/schema'
import { api } from '../api/client'
import { errorText, unwrap } from '../api/transport'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { displayTime } from '../lib/presentation'

const props = defineProps<{ contestKey: string; allEntries?: boolean; frozen?: boolean }>()
const summary = shallowRef<components['schemas']['ContestRatingSummary'] | null>()
const revision = ref(0)
const error = useFeedback()
const groups = computed(() =>
  summary.value
    ? [
        {
          label: t('队伍评分'),
          entries: summary.value.teams,
          count: summary.value.settlement.teams,
        },
        {
          label: t('个人评分'),
          entries: summary.value.individuals,
          count: summary.value.settlement.participants,
        },
      ].filter((group) => group.entries.length)
    : [],
)

watch(
  [() => props.contestKey, () => props.frozen, revision],
  async ([key], _, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    error.value = ''
    summary.value = undefined
    try {
      const data = unwrap(
        await api.GET('/api/v1/contests/{key}/rating-changes', {
          params: { path: { key }, query: { all_entries: props.allEntries } },
          signal: request.signal,
        }),
      )
      if (!request.signal.aborted) summary.value = data
    } catch (cause) {
      if (!request.signal.aborted) error.value = () => errorText(cause)
    }
  },
  { immediate: true },
)
</script>
<template>
  <section class="changes">
    <header>
      <strong>{{ t('比赛评分') }}</strong>
      <span v-if="error" role="alert">{{ error }}</span>
      <span v-else-if="summary === undefined" role="status">{{ t('正在读取比赛评分…') }}</span>
      <span v-else-if="!summary">{{ t('待结算') }}</span>
      <span v-else
        >{{ summary.settlement.title }} · {{ t('已结算') }} ·
        {{ displayTime(summary.settlement.settled_at) }}</span
      >
      <el-button v-if="error || summary === null" size="small" @click="revision++">{{
        t('刷新')
      }}</el-button>
    </header>
    <p v-if="summary && !groups.length">
      {{ frozen ? t('解封后显示评分变化。') : t('本场没有可显示的评分变化。') }}
    </p>
    <div v-for="group in groups" :key="group.label" class="changes-list">
      <table>
        <thead>
          <tr>
            <th>{{ group.label }}</th>
            <th>{{ t('名次') }}</th>
            <th>Rating</th>
            <th>{{ t('变化值') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="entry in group.entries" :key="entry.name">
            <th scope="row">{{ entry.name }}</th>
            <td>{{ entry.rank }} / {{ group.count }}</td>
            <td>{{ entry.old_rating }} → {{ entry.new_rating }}</td>
            <td>
              <strong
                >{{ entry.new_rating > entry.old_rating ? '+' : ''
                }}{{ entry.new_rating - entry.old_rating }}</strong
              >
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
<style scoped>
.changes {
  padding: 1rem;
  margin: 1rem 0;
  background: var(--surface-soft);
  border-radius: 0.65rem;
}
header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.8rem;
}
.changes-list {
  max-height: 40vh;
  overflow: auto;
  margin-top: 0.5rem;
}
table {
  width: 100%;
  text-align: left;
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
thead th {
  position: sticky;
  top: 0;
  background: var(--surface-raised);
}
th,
td {
  padding: 0.45rem 0.8rem;
  border-bottom: 1px solid var(--line);
}
</style>
