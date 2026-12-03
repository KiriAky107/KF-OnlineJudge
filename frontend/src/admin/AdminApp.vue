<script setup lang="ts">
import { showActionError } from '../lib/actionError'
import RouteProgress from '../components/RouteProgress.vue'
import AccountName from '../components/AccountName.vue'
import RouteOutlet from '../components/RouteOutlet.vue'
import { useRoute, useRouter } from 'vue-router'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useSession } from '../composables/useSession'
import { clearIntents } from './intents'
import { canOpenSection } from './roles'
import { errorText } from '../api/transport'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import ThemeToggle from '../components/ThemeToggle.vue'
import UiIcon from '../components/UiIcon.vue'
import { adminGroups } from './navigation'
const route = useRoute(),
  router = useRouter(),
  session = useSession()
const identityError = ref('')
const groups = computed(() =>
  adminGroups
    .map((group) => ({
      ...group,
      sections: group.sections.filter((s) => canOpenSection(session.user.value?.role, s.id)),
    }))
    .filter((group) => group.sections.length),
)
const sectionId = computed(() => route.path.split('/')[1] || 'overview')
const group = computed(() =>
  groups.value.find((g) => g.sections.some((s) => s.id === sectionId.value)),
)
const section = computed(() => group.value?.sections.find((s) => s.id === sectionId.value))
const child = computed(() => route.meta.title)
watch(session.user, (user) => {
  if (!user) {
    clearIntents()
    if (!route.meta.public) void router.replace({ path: '/login', query: { next: route.fullPath } })
  } else if (
    !canOpenSection(user.role, route.path.split('/')[1] || 'overview') &&
    !route.meta.public
  )
    void router.replace('/forbidden')
})
async function revalidate() {
  if (document.hidden || route.meta.public) return
  try {
    await session.refresh()
    identityError.value = ''
  } catch (e) {
    identityError.value = errorText(e)
    await router.replace('/unavailable')
  }
}
async function logout() {
  try {
    await session.logout()
    clearIntents()
    await router.replace('/login')
  } catch (e) {
    showActionError(e)
  }
}
onMounted(() => {
  window.addEventListener('focus', revalidate)
  document.addEventListener('visibilitychange', revalidate)
})
onUnmounted(() => {
  window.removeEventListener('focus', revalidate)
  document.removeEventListener('visibilitychange', revalidate)
})
</script>
<template>
  <el-config-provider :locale="zhCn">
    <RouteProgress />
    <div class="admin-application">
      <header class="admin-app-header">
        <a href="/admin/index.html" class="brand"
          ><span class="brand-mark">KF.</span
          ><span class="brand-name">管理控制台<small>ADMIN CONSOLE</small></span></a
        >

        <button v-if="session.user.value" class="admin-signout" @click="logout">
          退出
          <AccountName
            :username="session.user.value.username"
            :nickname="session.user.value.nickname"
          />
        </button>
        <ThemeToggle />
        <a href="/" class="admin-return">返回前台 <UiIcon name="arrow" /></a>
      </header>
      <nav v-if="!route.meta.public" class="admin-app-nav" aria-label="管理导航">
        <section v-for="item in groups" :key="item.title" :aria-label="item.title">
          <h2>{{ item.title }}</h2>
          <RouterLink
            v-for="link in item.sections"
            :key="link.id"
            :aria-label="link.title"
            :title="link.title"
            :to="link.id === 'overview' ? '/' : '/' + link.id"
            :class="{ active: sectionId === link.id }"
          >
            <UiIcon :name="link.icon" /><span>{{ link.title }}</span>
          </RouterLink>
        </section>
      </nav>
      <main class="admin-app-main" :class="{ 'public-entry': route.meta.public }">
        <nav v-if="section && !route.meta.public" class="admin-breadcrumb" aria-label="面包屑">
          <RouterLink to="/">管理控制台</RouterLink><span>/</span>
          <template v-if="group?.title !== section.title"
            >{{ group?.title }} <span>/</span></template
          >
          <RouterLink v-if="child" :to="'/' + section.id">{{ section.title }}</RouterLink
          ><template v-else>{{ section.title }}</template>
          <template v-if="child"><span>/</span>{{ child }}</template>
        </nav>
        <p v-if="identityError" class="admin-feedback" role="alert">{{ identityError }}</p>
        <RouteOutlet />
      </main>
    </div>
  </el-config-provider>
</template>
