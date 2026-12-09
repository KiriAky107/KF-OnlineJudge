<script setup lang="ts">
import type { components } from '../api/generated/schema'
import { t } from '../i18n'
import { displayTime } from '../lib/presentation'
import { judgementLabel } from '../lib/judgementStatus'
import PanelCard from './PanelCard.vue'
import ProfileLock from './ProfileLock.vue'

defineProps<{ profile: components['schemas']['ProfileDetails'] }>()
</script>

<template>
  <PanelCard :title="t('笔记')" icon="document">
    <template v-if="profile.is_owner" #actions>
      <ProfileLock v-if="!profile.public_notes" owner />
      <RouterLink :to="{ name: 'profile-notes', params: { username: profile.username } }">
        {{ t('我的笔记') }}
      </RouterLink>
    </template>
    <ProfileLock v-if="!profile.is_owner && !profile.public_notes" />
    <p v-else-if="!profile.notes.length" class="muted">{{ t('暂无笔记') }}</p>
    <ul v-else class="profile-content-list">
      <li v-for="(note, index) in profile.notes" :key="index">
        <details>
          <summary>{{ note.problem_title }}</summary>
          <p class="profile-note-text">{{ note.note }}</p>
        </details>
      </li>
    </ul>
  </PanelCard>

  <PanelCard v-if="!profile.is_owner" :title="t('最近评测')" icon="submissions">
    <ProfileLock v-if="!profile.public_submissions" />
    <p v-else-if="!profile.recent_submissions.length" class="muted">{{ t('暂无提交') }}</p>
    <ul v-else class="profile-content-list">
      <li v-for="submission in profile.recent_submissions" :key="submission.id">
        <div class="profile-content-row">
          <RouterLink
            v-if="submission.problem_slug"
            :to="{ name: 'problem-workspace', params: { id: submission.problem_slug } }"
          >
            {{ submission.problem_title }}
          </RouterLink>
          <span>{{ judgementLabel(submission.state, submission.verdict) }}</span>
          <time class="muted" :datetime="submission.created_at">
            {{ displayTime(submission.created_at) }}
          </time>
        </div>
      </li>
    </ul>
  </PanelCard>

  <PanelCard :title="t('成就')" icon="contests">
    <template v-if="profile.is_owner && !profile.public_achievements" #actions>
      <ProfileLock owner />
    </template>
    <ProfileLock v-if="!profile.is_owner && !profile.public_achievements" />
    <p v-else-if="!profile.achievements.length" class="muted">{{ t('暂无成就') }}</p>
    <ul v-else class="profile-content-list">
      <li v-for="achievement in profile.achievements" :key="achievement.kind">
        {{ t('第一次通过一道题') }}
      </li>
    </ul>
  </PanelCard>

  <PanelCard :title="t('公开训练集')" icon="trainings">
    <p v-if="!profile.public_trainings.length" class="muted">{{ t('暂无公开训练集') }}</p>
    <ul v-else class="profile-content-list">
      <li v-for="plan in profile.public_trainings" :key="plan.id">
        <div class="profile-content-row">
          <RouterLink :to="{ name: 'public-training-detail', params: { id: plan.id } }">
            {{ plan.title }}
          </RouterLink>
          <span>{{ t('{0} 道题', plan.item_count) }}</span>
          <time class="muted" :datetime="plan.created_at">{{ displayTime(plan.created_at) }}</time>
        </div>
      </li>
    </ul>
  </PanelCard>
</template>

<style scoped>
.profile-content-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.profile-content-list li {
  padding-block: 0.6rem;
}
.profile-content-list li + li {
  border-top: 1px solid var(--line);
}
.profile-content-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.4rem 0.85rem;
}
.profile-content-row a {
  flex: 1 1 12rem;
  overflow-wrap: anywhere;
}
.profile-note-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
details > summary {
  cursor: pointer;
}
</style>
