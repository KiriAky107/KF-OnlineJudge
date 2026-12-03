<script setup lang="ts">
import { showActionError } from '../lib/actionError'
import RouteProgress from '../components/RouteProgress.vue'
import AccountName from '../components/AccountName.vue'
import RouteOutlet from '../components/RouteOutlet.vue'
import { useRoute, useRouter } from 'vue-router'
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useSession } from '../composables/useSession'
import { clearIntents } from './intents'
import { canOpenSection } from './roles'
import { errorText } from '../api/transport'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import ThemeToggle from '../components/ThemeToggle.vue'
import UiIcon from '../components/UiIcon.vue'
import { adminSections } from './navigation'
const route = useRoute(),
  router = useRouter(),
  session = useSession()
const identityError = ref('')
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
        <span class="admin-app-label">管理权限由服务端核验</span>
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
      <nav class="admin-app-nav" aria-label="管理导航">
        <RouterLink
          v-for="section in adminSections.filter((item) =>
            canOpenSection(session.user.value?.role, item.id),
          )"
          :key="section.id"
          :to="section.id === 'overview' ? '/' : '/' + section.id"
          :aria-label="section.title"
          :class="{
            active: (route.path.split('/')[1] || 'overview') === section.id,
          }"
          ><UiIcon :name="section.icon" /><span>{{ section.title }}</span></RouterLink
        >
      </nav>
      <main class="admin-app-main">
        <p v-if="identityError" class="admin-feedback" role="alert">{{ identityError }}</p>
        <RouteOutlet />
      </main>
      <footer class="admin-app-footer">
        KF OnlineJudge / 管理控制台<span>已接通题目维护和技能审核</span>
      </footer>
    </div>
  </el-config-provider>
</template>
