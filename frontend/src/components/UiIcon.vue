<script setup lang="ts">
import { computed } from 'vue'
import {
  House,
  Fold,
  Grid,
  Collection,
  Trophy,
  Tickets,
  Histogram,
  ChatDotRound,
  UserFilled,
  InfoFilled,
  Setting,
  ArrowRight,
  Refresh,
  Search,
  Monitor,
  Bell,
  ArrowDown,
  Reading,
  Document,
  Clock,
  Connection,
  FolderOpened,
  Moon,
  Sunny,
  ChatLineRound,
  FullScreen,
  Close,
  Operation,
  Position,
  DArrowRight,
  View,
  Picture,
} from '@element-plus/icons-vue'
const props = defineProps<{ name: string }>()
const icons = {
  home: House,
  menu: Fold,
  problems: Grid,
  trainings: Collection,
  contests: Trophy,
  submissions: Tickets,
  rankings: Histogram,
  discussions: ChatDotRound,
  teams: UserFilled,
  about: InfoFilled,
  settings: Setting,
  arrow: ArrowRight,
  refresh: Refresh,
  search: Search,
  monitor: Monitor,
  bell: Bell,
  down: ArrowDown,
  reading: Reading,
  document: Document,
  clock: Clock,
  connection: Connection,
  folder: FolderOpened,
  moon: Moon,
  sun: Sunny,
  chat: ChatLineRound,
  expand: FullScreen,
  close: Close,
  dock: Operation,
  send: Position,
  collapse: DArrowRight,
  view: View,
  picture: Picture,
}
const icon = computed(() => icons[props.name as keyof typeof icons] ?? Document)
</script>
<template>
  <el-icon aria-hidden="true">
    <svg v-if="name === 'assistant'" viewBox="0 0 24 24" fill="none">
      <path
        d="M7 4H4v16h3m10-16h3v16h-3"
        stroke="currentColor"
        stroke-width="1.7"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
      <path
        d="M12 6.5l1.6 3.9 3.9 1.6-3.9 1.6-1.6 3.9-1.6-3.9-3.9-1.6 3.9-1.6z"
        fill="currentColor"
      />
    </svg>
    <svg v-else-if="name === 'assistant-face'" viewBox="0 0 24 24" fill="none">
      <path
        d="M7 4H4v16h3m10-16h3v16h-3m-7-5h4"
        stroke="currentColor"
        stroke-width="1.7"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
      <circle cx="9" cy="10" r="1" fill="currentColor" />
      <circle cx="15" cy="10" r="1" fill="currentColor" />
    </svg>
    <svg v-else-if="name === 'dice'" viewBox="0 0 24 24" fill="none">
      <rect x="3" y="3" width="18" height="18" rx="4" stroke="currentColor" stroke-width="1.7" />
      <path
        d="M8 8h.01m7.99 0h.01M12 12h.01M8 16h.01m7.99 0h.01"
        stroke="currentColor"
        stroke-width="2.8"
        stroke-linecap="round"
      />
    </svg>
    <svg v-else-if="name === 'heart' || name === 'heart-filled'" viewBox="0 0 24 24">
      <path
        d="M12 20.5 3.9 12.7a5.3 5.3 0 0 1 7.5-7.5l.6.6.6-.6a5.3 5.3 0 0 1 7.5 7.5Z"
        :fill="name === 'heart-filled' ? 'currentColor' : 'none'"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linejoin="round"
      />
    </svg>
    <component :is="icon" v-else />
  </el-icon>
</template>
