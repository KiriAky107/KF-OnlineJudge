<script setup lang="ts">
import { computed } from 'vue'
import { useSession } from '../composables/useSession'
import { canOpenSection } from './roles'
const { user } = useSession()
import { useRoute } from 'vue-router'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import { adminSections } from './navigation'
const route = useRoute()
const section = computed(() => String(route.params.section || 'overview'))
const current = computed(() => adminSections.find((item) => item.id === section.value))
</script>
<template>
  <PageHeading :title="current?.title ?? '页面不存在'" />
  <PanelCard v-if="section === 'overview'" title="管理工作台" icon="connection">
    <RouterLink to="/problems">打开题目维护</RouterLink>
    <RouterLink v-if="canOpenSection(user?.role, 'judges')" to="/judges"
      >查看判题节点与任务积压</RouterLink
    ></PanelCard
  >
  <PanelCard v-else-if="current" :title="`${current.title} · 预览`" :icon="current.icon"
    ><el-tag type="info">尚未开放</el-tag></PanelCard
  >
  <PanelCard v-else title="无此管理页面" icon="connection"
    ><RouterLink to="/">返回管理工作台</RouterLink></PanelCard
  >
</template>
