<script setup lang="ts">
import { t } from '../i18n'
import { computed } from 'vue'
import DisclosureHeading from './DisclosureHeading.vue'
import type { components } from '../api/generated/schema'
import { trainingRankingLabels } from '../api/trainingRanking'
import { learningFailure } from '../lib/learningFailures'
import { judgementLabel } from '../lib/judgementStatus'
import { displayTime } from '../lib/presentation'
import { comparisonCaseLabels } from '../lib/submissionReview'
import JudgementStatus from './JudgementStatus.vue'
import PanelCard from './PanelCard.vue'
import LearningRunTrace from './LearningRunTrace.vue'
import LearningModelHint from './LearningModelHint.vue'
import LearningModelReasoning from './LearningModelReasoning.vue'
import StatementMarkdown from './StatementMarkdown.vue'
import LearningCodeEvidence from './LearningCodeEvidence.vue'
import LearningRunFeedback from './LearningRunFeedback.vue'
import TrainingFeedbackSource from './TrainingFeedbackSource.vue'
import TrainingGoalCoverage from './TrainingGoalCoverage.vue'
import TrainingPrerequisites from './TrainingPrerequisites.vue'
import TrainingTimingSource from './TrainingTimingSource.vue'

type Run = components['schemas']['AgentRunView']
defineProps<{ run: Run; busy: boolean }>()
defineEmits<{ save: []; cancel: []; refresh: []; feedback: [run: Run] }>()

const labels = computed<Record<Run['state'], string>>(() => ({
  queued: t('排队中'),
  running: t('执行中'),
  retry_wait: t('等待重试'),
  cancel_requested: t('正在取消'),
  cancelled: t('已取消'),
  succeeded: t('已完成'),
  failed: t('执行失败'),
}))
const modelIssues = computed<
  Record<
    Exclude<NonNullable<components['schemas']['GuidedHelpResult']['model_status']>, 'generated'>,
    string
  >
>(() => ({
  unavailable: t('模型服务未返回可用内容。'),
  uncertain: t('未能确认模型上次是否返回。'),
  budget_exhausted: t('模型调用额度已满。'),
  context_limit: t('当前问题和必要证据超出模型上下文预算。'),
  output_limit: t('模型输出达到上限。'),
  insufficient_evidence: t('缺少生成模型回复所需的记录。'),
  source_model_unavailable: t('源码分析需要可用的本机模型。'),
}))
const focusLabels = computed(() => ({
  wrong_answer: t('答案错误'),
  compilation_error: t('编译失败'),
  later_accepted: t('同版本后次通过'),
}))
</script>

<template>
  <article
    v-if="run.chat || run.review_question"
    class="chat-reply"
    :aria-label="t('学习助手回复')"
  >
    <div class="chat-reply-content">
      <LearningModelReasoning
        v-if="run.result?.model_hint?.reasoning || run.partial_reasoning"
        :text="run.result?.model_hint?.reasoning ?? run.partial_reasoning ?? ''"
        :kind="run.partial_reasoning ? 'text' : run.result?.model_hint?.reasoning_kind"
        :thinking="run.state === 'running'"
      />
      <LearningRunTrace :key="run.run_id" :run-id="run.run_id" :chat-run="run" />
      <template
        v-if="run.result?.purpose === 'guided_help' || run.result?.purpose === 'submission_review'"
      >
        <StatementMarkdown
          v-if="run.result.model_hint"
          class="chat-answer-text"
          :source="run.result.model_hint.text"
          :links="false"
          highlight-code
        />
        <p
          v-else-if="run.result.model_status && run.result.model_status !== 'generated'"
          role="status"
        >
          {{ modelIssues[run.result.model_status] }}
        </p>
      </template>
      <p v-else-if="run.state === 'failed'" role="alert">
        {{ learningFailure(run.failure_code) }}
      </p>
      <p v-else-if="run.state === 'cancelled'" role="status">{{ t('本次提问已取消。') }}</p>
      <StatementMarkdown
        v-else-if="run.partial_answer && run.state === 'running'"
        class="chat-answer-text streaming-answer"
        :source="run.partial_answer"
        :links="false"
        highlight-code
      />
      <div class="chat-reply-actions">
        <el-button
          v-if="['queued', 'running', 'retry_wait'].includes(run.state)"
          text
          size="small"
          :disabled="busy"
          @click="$emit('cancel')"
          >{{ t('停止') }}</el-button
        >
        <el-button
          v-if="!run.result && run.state !== 'cancelled'"
          text
          size="small"
          :disabled="busy"
          @click="$emit('refresh')"
          >{{ t('刷新状态') }}</el-button
        >
      </div>
      <details
        v-if="run.result?.purpose === 'guided_help' && run.result.model_hint"
        class="chat-feedback"
      >
        <DisclosureHeading icon="chat" tone="muted">{{ t('反馈') }}</DisclosureHeading>
        <LearningRunFeedback
          :key="run.run_id"
          :run-id="run.run_id"
          :purpose="run.result.purpose"
          :saved="run.feedback"
          @saved="$emit('feedback', $event)"
        />
      </details>
    </div>
  </article>
  <PanelCard
    v-if="!run.chat && (!run.review_question || run.result?.purpose === 'submission_review')"
    :title="run.review_question ? t('复盘依据') : t('运行结果')"
    icon="trainings"
  >
    <template v-if="!run.review_question" #actions
      ><el-button :disabled="busy" @click="$emit('refresh')">{{ t('刷新') }}</el-button></template
    >
    <div class="stack">
      <p v-if="!run.review_question" role="status">
        {{ labels[run.state] }} · {{ displayTime(run.created_at) }}
      </p>
      <p v-if="run.state === 'failed'" role="alert">
        {{ learningFailure(run.failure_code) }}
      </p>
      <div v-if="['queued', 'running', 'retry_wait'].includes(run.state)">
        <el-button :disabled="busy" @click="$emit('cancel')">{{ t('取消运行') }}</el-button>
      </div>
      <template v-if="run.result">
        <template v-if="run.result.purpose === 'submission_review'">
          <p>
            <template v-if="run.result.evidence_as_of">
              {{
                t(
                  '评测记录 · {0} 至 {1}',
                  displayTime(run.result.since),
                  displayTime(run.result.evidence_as_of),
                )
              }}
            </template>
            <template v-else>{{ t('记录起点 {0}', displayTime(run.result.since)) }}</template>
            <span v-if="run.result.truncated"> {{ t('· 仅显示部分记录') }}</span>
          </p>
          <p v-if="run.result.anchor_submission_id" class="small muted">
            <RouterLink :to="'/submissions/' + run.result.anchor_submission_id">
              {{ t('所选提交') }}
            </RouterLink>
            {{ t('及同题目版本、同语言的更早提交') }}
          </p>
          <ul v-if="run.result.records.length">
            <li v-for="row in run.result.records" :key="row.submission_id">
              <RouterLink class="evidence-link" :to="'/submissions/' + row.submission_id">
                {{ displayTime(row.submitted_at) }}
                <JudgementStatus :state="row.state" :verdict="row.verdict" />
              </RouterLink>
            </li>
          </ul>
          <ul v-if="run.result.comparisons.length">
            <li v-for="pair in run.result.comparisons" :key="pair.later_submission_id">
              <RouterLink :to="'/submissions/' + pair.earlier_submission_id">{{
                t('前次提交')
              }}</RouterLink>
              →
              <RouterLink :to="'/submissions/' + pair.later_submission_id">{{
                t('后次提交')
              }}</RouterLink>
              {{
                pair.outcome === 'later_accepted'
                  ? t(' · 后次通过')
                  : pair.outcome === 'later_non_accepted'
                    ? t(' · 后次仍未通过')
                    : ''
              }}
            </li>
          </ul>
          <p
            v-if="
              run.result.model_status === 'generated' &&
              run.result.model_review_basis === 'evaluations' &&
              !run.result.model_hint?.review_resources
            "
            class="small muted"
          >
            {{ t('模型建议参考了评测统计，具体记录可在上方打开。') }}
          </p>
          <p
            v-else-if="
              run.result.model_status === 'generated' &&
              run.result.model_review_basis === 'evaluations_and_code_counts'
            "
            class="small muted"
          >
            {{ t('模型建议参考了评测计数和已授权的代码证据统计。') }}
          </p>
          <p
            v-else-if="
              run.result.model_status === 'generated' &&
              run.result.model_review_basis === 'evaluations_and_control_flow'
            "
            class="small muted"
          >
            {{ t('模型建议参考了评测统计及已授权的修改区段关键字计数。') }}
          </p>
          <p
            v-else-if="
              run.result.model_status === 'generated' &&
              run.result.model_review_basis === 'evaluations_and_comparison_cases'
            "
            class="small muted"
          >
            {{ t('模型建议参考了评测统计及已授权的比较条件计数。') }}
          </p>
          <LearningModelHint
            v-if="!run.review_question"
            :hint="run.result.model_hint"
            :status="run.result.model_status"
            :context="run.result.model_review_basis === 'source_excerpt' ? 'source' : 'review'"
          />
          <p
            v-if="
              run.result.model_hint?.source_line &&
              (run.result.code?.source || run.result.anchor_submission_id)
            "
            class="small review-focus"
          >
            {{ t('模型引用 · 第 {0} 行', run.result.model_hint.source_line) }}
            <RouterLink
              :to="
                '/submissions/' +
                (run.result.code?.source.submission_id ?? run.result.anchor_submission_id)
              "
            >
              {{ t('查看原提交') }}
            </RouterLink>
          </p>
          <p v-if="run.result.model_hint?.review_comparison_case" class="small review-focus">
            {{
              t(
                '模型建议优先核对 · {0}',
                comparisonCaseLabels[run.result.model_hint.review_comparison_case],
              )
            }}
          </p>
          <p v-if="run.result.model_focus" class="small review-focus">
            {{ t('已复核的评测 · {0}', focusLabels[run.result.model_focus.category]) }}
            <RouterLink :to="'/submissions/' + run.result.model_focus.evidence.submission_id">
              {{ t('查看评测') }}
            </RouterLink>
          </p>
          <p v-else-if="run.result.model_hint?.review_focus" class="small muted">
            {{ t('评测线索待核对 · {0}', focusLabels[run.result.model_hint.review_focus]) }}
          </p>
        </template>
        <template v-else-if="run.result.purpose === 'guided_help'">
          <h3>
            {{
              {
                concept: t('概念提示'),
                location: t('位置线索'),
                local_change: t('局部修改建议'),
              }[run.result.delivered_level ?? 'concept']
            }}
          </h3>
          <p>{{ run.result.hint }}</p>
          <pre v-if="run.result.hint_example"><code>{{ run.result.hint_example }}</code></pre>
          <p v-if="run.result.model_hint_basis === 'topic_and_verdict'" class="small muted">
            {{ t('模型提示参考了所选主题及下方本人评测的判定类别。') }}
          </p>
          <LearningModelHint :hint="run.result.model_hint" :status="run.result.model_status" />
          <RouterLink
            v-if="run.result.evidence"
            class="evidence-link"
            :to="'/submissions/' + run.result.evidence.submission_id"
          >
            {{ t('查看提示依据') }}
            <JudgementStatus
              :state="run.result.evidence.state"
              :verdict="run.result.evidence.verdict"
            />
          </RouterLink>
          <p v-if="run.result.evidence && run.result.evidence_as_of" class="small muted">
            {{ t('评测依据截至 {0}', displayTime(run.result.evidence_as_of)) }}
          </p>
        </template>
        <template v-else>
          <p v-if="run.result.goal">{{ t('目标 · {0}', run.result.goal) }}</p>
          <p v-if="run.result.evidence_as_of" class="small muted">
            {{ t('学习记录截至 {0}', displayTime(run.result.evidence_as_of)) }}
          </p>
          <p v-if="run.result.ranking_profile" class="small muted">
            {{ t('排序侧重 · {0}', trainingRankingLabels[run.result.ranking_profile]) }}
          </p>
          <template v-if="run.result.purpose === 'focused_training'">
            <p>{{ t('每日 {0} 分钟', run.result.daily_minutes) }}</p>
            <TrainingGoalCoverage
              v-if="run.result.goal_coverage"
              :coverage="run.result.goal_coverage"
            />
          </template>
          <template v-else>
            <p v-if="run.result.available_minutes != null">
              {{
                t('本次 {0} 分钟 · {1} 道题', run.result.available_minutes, run.result.items.length)
              }}
            </p>
            <p v-if="run.result.tags?.length" class="small muted">
              {{ run.result.tags.join(' · ') }}
            </p>
            <p>
              {{
                t('周期 {0} 天 · 每周 {1} 次', run.result.cycle_days, run.result.sessions_per_week)
              }}
            </p>
            <details v-if="run.result.evidence.length">
              <DisclosureHeading icon="reading">{{ t('复习依据') }}</DisclosureHeading>
              <ul>
                <li v-for="row in run.result.evidence" :key="row.submission_id">
                  <RouterLink :to="'/submissions/' + row.submission_id">
                    {{ displayTime(row.submitted_at) }} ·
                    {{ judgementLabel(row.state, row.verdict) }}
                  </RouterLink>
                </li>
              </ul>
            </details>
          </template>
          <ol v-if="run.result.items.length">
            <li v-for="item in run.result.items" :key="item.problem_version_id">
              <RouterLink :to="'/problems/' + item.problem_version_id">{{ item.title }}</RouterLink>
              <p class="small muted">
                {{ item.objective
                }}{{ item.estimated_minutes ? t(' · 约 {0} 分钟', item.estimated_minutes) : '' }}
              </p>
              <p
                v-if="run.result.purpose === 'focused_training' && run.result.goal_coverage"
                class="small muted"
              >
                {{ item.tags.join(' / ') }}
              </p>
              <TrainingTimingSource v-if="item.timing" :timing="item.timing" />
              <TrainingPrerequisites
                v-if="item.prerequisites?.length"
                :proofs="item.prerequisites"
              />
              <TrainingFeedbackSource
                v-if="item.feedback_evidence"
                :evidence="item.feedback_evidence"
              />
            </li>
          </ol>
          <LearningModelHint
            :hint="run.result.model_hint"
            :status="run.result.model_status"
            context="plan"
          />
          <div v-if="run.result.items.length">
            <el-button type="primary" :disabled="busy" @click="$emit('save')">{{
              t('确认保存训练计划')
            }}</el-button>
          </div>
        </template>
        <LearningCodeEvidence
          v-if="
            (run.result.purpose === 'guided_help' || run.result.purpose === 'submission_review') &&
            run.result.code
          "
          :code="run.result.code"
        />
        <ul v-if="run.result.gaps.length" class="small muted">
          <li v-for="gap in run.result.gaps" :key="gap">{{ gap }}</li>
        </ul>
        <LearningRunFeedback
          v-if="run.state === 'succeeded'"
          :key="run.run_id"
          :run-id="run.run_id"
          :purpose="run.result.purpose"
          :saved="run.feedback"
          @saved="$emit('feedback', $event)"
        />
      </template>
      <LearningRunTrace v-if="!run.review_question" :key="run.run_id" :run-id="run.run_id" />
    </div>
  </PanelCard>
</template>

<style scoped>
.chat-reply-content {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.4rem;
}
.chat-answer-text {
  animation: answer-enter 200ms ease-out both;
}
.streaming-answer::after {
  content: '';
  display: inline-block;
  width: 0.45em;
  height: 0.85em;
  background: var(--el-color-primary);
  animation: answer-cursor 1s steps(2) infinite;
}
@keyframes answer-cursor {
  50% {
    opacity: 0;
  }
}
@media (prefers-reduced-motion: reduce) {
  .streaming-answer::after {
    animation: none;
  }
}
.chat-reply-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}
.chat-reply-actions:empty {
  display: none;
}
.chat-reply-actions :deep(.el-button) {
  margin-inline-start: 0;
  padding-inline: 0.3rem;
}
.chat-feedback summary {
  cursor: pointer;
  color: var(--secondary-ink);
  font-size: 0.85rem;
}
@keyframes answer-enter {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
}
@media (prefers-reduced-motion: reduce) {
  .chat-answer-text {
    animation: none;
  }
}

ol,
ul {
  margin: 0;
  padding-left: 1.25rem;
}
li + li {
  margin-top: 0.35rem;
}
.evidence-link {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.review-focus {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  color: var(--el-text-color-regular);
}
a {
  color: var(--el-color-primary-dark-2);
}
</style>
