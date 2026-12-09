<script setup lang="ts">
import AccountName from './AccountName.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { components } from '../api/generated/schema'
import { t } from '../i18n'
import { contestProblemLabel, standingId } from '../lib/contest'
import ContestStandingsTable from './ContestStandingsTable.vue'

const props = defineProps<{
  sequence: components['schemas']['ContestResolver']
  title: string
  administrator: boolean
  unfreezing: boolean
}>()
const emit = defineEmits<{ close: []; unfreeze: [] }>()
const board = ref(props.sequence.initial)
const index = ref(0)
const speed = ref(1)
const playing = ref(false)
const stage = ref<HTMLElement>()
const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
const total = computed(() => props.sequence.events.length)
const finished = computed(() => index.value === total.value)
const last = computed(() => props.sequence.events[index.value - 1])
const reveal = computed(
  () =>
    last.value && {
      account: standingId(last.value.row),
      version: last.value.version_id,
    },
)

function advance() {
  if (finished.value) return
  const event = props.sequence.events[index.value]!
  const rows = board.value.rows.slice()
  rows.splice(event.from_position - 1, 1)
  rows.splice(event.to_position - 1, 0, event.row)
  board.value = { ...board.value, rows }
  index.value++
  if (finished.value) playing.value = false
  void nextTick(() => {
    const row = stage.value?.querySelector(`[data-standing-account="${standingId(event.row)}"]`)
    row?.scrollIntoView({
      block: 'nearest',
      inline: 'nearest',
      behavior: motion.matches ? 'instant' : 'smooth',
    })
  })
}

watch([playing, speed, index], ([active, rate], _, cleanup) => {
  if (!active) return
  const timer = window.setTimeout(advance, 1300 / rate)
  cleanup(() => window.clearTimeout(timer))
})

function revealNext() {
  playing.value = false
  advance()
  stage.value?.focus()
}

function keyboard(event: KeyboardEvent) {
  if (
    ![' ', 'Enter'].includes(event.key) ||
    event.isComposing ||
    (event.target as HTMLElement).closest('button, input, [role="combobox"]')
  )
    return
  event.preventDefault()
  if (!event.repeat) revealNext()
}

function focusStage() {
  void nextTick(() => {
    stage.value?.focus({ preventScroll: true })
    stage.value?.querySelector('tbody tr:last-child')?.scrollIntoView({ block: 'nearest' })
  })
}

onBeforeUnmount(() => (playing.value = false))
</script>

<template>
  <el-dialog
    :model-value="true"
    :title="t('{0} · 滚榜', title)"
    fullscreen
    append-to-body
    :close-on-click-modal="false"
    class="contest-resolver-dialog"
    @open-auto-focus="focusStage"
    @keydown="keyboard"
    @close="emit('close')"
  >
    <section ref="stage" class="resolver-stage" tabindex="-1">
      <div class="resolver-controls">
        <el-button type="primary" :disabled="finished" @click="revealNext">
          {{ t('揭晓下一格') }}
        </el-button>
        <el-button :disabled="finished" @click="playing = !playing">{{
          playing ? t('暂停') : t('自动播放')
        }}</el-button>
        <el-select v-model="speed" :aria-label="t('播放倍速')" class="resolver-speed">
          <el-option v-for="rate in [0.5, 1, 2, 3]" :key="rate" :label="rate + '×'" :value="rate" />
        </el-select>
        <el-button v-if="finished && administrator" :loading="unfreezing" @click="emit('unfreeze')">
          {{ t('解封榜单') }}
        </el-button>
      </div>
      <div class="resolver-meta">
        <span>{{ t('Space / Enter 单步揭晓') }}</span>
        <strong>{{ t('已揭晓 {0} / {1}', index, total) }}</strong>
      </div>
      <p role="status" class="resolver-status">
        <template v-if="last">
          <span v-if="last.row.team">{{ last.row.team.name }}</span>
          <AccountName v-else :username="last.row.username" />
          ·
          {{ contestProblemLabel(board.version_ids.indexOf(last.version_id)) }} ·
          {{ t('排位 {0} → {1}', last.from_position, last.to_position) }}
        </template>
        <span v-if="finished">{{ t('滚榜完成') }}</span>
      </p>
      <ContestStandingsTable :board="board" :reveal="reveal" resolving />
    </section>
  </el-dialog>
</template>

<style scoped>
.resolver-stage {
  max-width: 96rem;
  margin: 0 auto;
}
.resolver-controls,
.resolver-meta,
.resolver-status {
  display: flex;
  align-items: center;
  gap: 0.65rem;
  flex-wrap: wrap;
}
.resolver-controls .el-button + .el-button {
  margin: 0;
}
.resolver-speed {
  width: 5.5rem;
}
.resolver-meta {
  justify-content: space-between;
  margin-block: 1rem 0.35rem;
  color: var(--muted);
}
.resolver-status {
  margin: 0 0 0.65rem;
  min-height: 1.4rem;
  color: var(--accent-ink);
}
</style>
<style>
@media (prefers-reduced-motion: reduce) {
  .dialog-fade-enter-active:has(.contest-resolver-dialog),
  .dialog-fade-leave-active:has(.contest-resolver-dialog),
  .dialog-fade-enter-active .contest-resolver-dialog,
  .dialog-fade-leave-active .contest-resolver-dialog {
    animation: none;
    transition: none;
  }
}
</style>
