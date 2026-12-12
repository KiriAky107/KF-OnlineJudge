<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { components } from '../api/generated/schema'
import { t } from '../i18n'
import PreservedText from './PreservedText.vue'

type Turns = NonNullable<components['schemas']['SelfTestDetail']['interaction_transcript']>
const props = defineProps<{ turns: Turns; truncated?: boolean }>()
const timeline = ref<HTMLElement>()
// Transport chunks may split one message. Keep their order and group exchanges by sender.
const rounds = computed(() => {
  const groups: Turns[] = []
  for (const turn of props.turns) {
    const group = groups.at(-1)
    if (
      !group ||
      (turn.direction === props.turns[0]?.direction && group.at(-1)?.direction !== turn.direction)
    )
      groups.push([turn])
    else group.push(turn)
  }
  return groups
})
function lastRound() {
  const last = timeline.value?.querySelector<HTMLDetailsElement>('details:last-child')
  if (last) {
    last.open = true
    last.scrollIntoView({ block: 'end' })
  }
}
async function copy(content: string) {
  try {
    await navigator.clipboard.writeText(content)
    ElMessage.success(t('已复制'))
  } catch {
    ElMessage.info(t('请手动复制'))
  }
}
</script>
<template>
  <section class="timeline" :aria-label="t('交互通信记录')">
    <header>
      <strong>{{ t('交互通信记录') }}</strong>
      <el-button v-if="turns.length" link type="primary" @click="lastRound">{{
        t('定位最后一轮')
      }}</el-button>
    </header>
    <div v-if="turns.length" ref="timeline" class="rounds" tabindex="0">
      <details v-for="(round, i) in rounds" :key="i" open>
        <summary>{{ t('第 {0} 轮', i + 1) }}</summary>
        <article
          v-for="(turn, j) in round"
          :key="j"
          :class="{ player: turn.direction === 'user_to_interactor' }"
        >
          <header>
            <b>{{
              t(turn.direction === 'interactor_to_user' ? '交互器 → 程序' : '程序 → 交互器')
            }}</b>
            <small v-if="turn.truncated">{{ t('本条已截断') }}</small>
            <el-button size="small" link @click="copy(turn.content)">{{ t('复制') }}</el-button>
          </header>
          <PreservedText :text="turn.content" />
        </article>
      </details>
    </div>
    <p v-else class="small muted">{{ t('未转发任何交互数据。') }}</p>
    <p v-if="truncated" role="note">{{ t('通信记录已截断，最多保留 16 KiB 或 200 条。') }}</p>
  </section>
</template>
<style scoped>
.timeline {
  margin-top: 1rem;
}
.rounds {
  max-height: 26rem;
  overflow: auto;
  padding: 0.25rem;
}
header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.4rem;
  flex-wrap: wrap;
}
summary {
  cursor: pointer;
  text-align: center;
  color: var(--secondary-ink);
  font-size: 0.8rem;
  margin: 0.5rem 0;
}
article {
  margin: 0.35rem 10% 0.35rem 0;
  padding: 0.5rem 0.75rem;
  border-radius: 8px;
  background: var(--accent-bg);
  border-inline-start: 3px solid var(--accent-ink);
}
.player {
  margin-inline: 10% 0;
  background: var(--success-soft);
  border-inline-start: 0;
  border-inline-end: 3px solid var(--success-ink);
}
article header {
  font-size: 0.8rem;
}
pre {
  margin: 0.25rem 0 0;
  font: 0.875rem/1.5 var(--judge-sample-font, monospace);
}
</style>
