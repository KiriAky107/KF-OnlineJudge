<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import RouteProgress from '../components/RouteProgress.vue'
import AccountName from '../components/AccountName.vue'
import RouteOutlet from '../components/RouteOutlet.vue'
import { useRoute, useRouter } from 'vue-router'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElDrawer } from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import { useSession } from '../composables/useSession'
import { siteLogo, siteName } from '../composables/useSiteBranding'
import { clearIntents } from './intents'
import { clearNodeCommands } from './nodeCommand'
import { canOpenSection } from './roles'
import { errorText } from '../api/transport'
import { elementLocale } from '../i18n/element'
import LocaleToggle from '../components/LocaleToggle.vue'
import ThemeToggle from '../components/ThemeToggle.vue'
import UiIcon from '../components/UiIcon.vue'
import AdminNavigation from './AdminNavigation.vue'
import { adminGroups } from './navigation'
const route = useRoute(),
  router = useRouter(),
  session = useSession()
const identityError = useFeedback()
const groups = computed(() =>
  adminGroups.value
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
const child = computed(() => route.meta.title && t(route.meta.title))
const navigationOpen = ref(false)
const narrowNavigation = window.matchMedia('(max-width: 760px)')
function closeNavigation() {
  navigationOpen.value = false
}
watch(() => route.path, closeNavigation)
watch(session.user, (user, previous) => {
  if (!user || (previous && (user.id !== previous.id || user.role !== previous.role)))
    clearNodeCommands()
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
    identityError.value = () => errorText(e)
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
  narrowNavigation.addEventListener('change', closeNavigation)
  window.addEventListener('focus', revalidate)
  document.addEventListener('visibilitychange', revalidate)
})
onUnmounted(() => {
  narrowNavigation.removeEventListener('change', closeNavigation)
  window.removeEventListener('focus', revalidate)
  document.removeEventListener('visibilitychange', revalidate)
})
</script>
<template>
  <el-config-provider :locale="elementLocale">
    <RouteProgress />
    <div class="admin-application">
      <header class="admin-app-header">
        <div class="admin-header-brand">
          <button
            v-if="!route.meta.public"
            type="button"
            class="admin-nav-toggle"
            :aria-label="t('管理导航')"
            :aria-expanded="navigationOpen"
            aria-controls="admin-mobile-navigation"
            aria-haspopup="dialog"
            @click="navigationOpen = true"
          >
            <UiIcon name="menu" />
          </button>
          <a href="/admin/index.html" class="brand">
            <img class="admin-brand-logo" :src="siteLogo" alt="" width="120" height="36" />
            <span class="brand-name"
              >{{ t('管理控制台') }}<small>{{ siteName }}</small></span
            >
          </a>
        </div>

        <div class="admin-header-actions">
          <button v-if="session.user.value" class="admin-signout" @click="logout">
            {{ t('退出') }}
            <AccountName
              disabled
              :username="session.user.value.username"
              :nickname="session.user.value.nickname"
            />
          </button>
          <LocaleToggle />
          <ThemeToggle />
          <a href="/" class="admin-return">{{ t('返回前台') }} <UiIcon name="arrow" /></a>
        </div>
      </header>
      <AdminNavigation
        v-if="!route.meta.public"
        class="admin-desktop-nav"
        :groups="groups"
        :section-id="sectionId"
      />
      <ElDrawer
        v-if="!route.meta.public"
        id="admin-mobile-navigation"
        v-model="navigationOpen"
        class="admin-nav-drawer"
        :title="t('管理导航')"
        direction="ltr"
        size="min(20rem, calc(100% - 2.5rem))"
        append-to-body
        destroy-on-close
      >
        <AdminNavigation :groups="groups" :section-id="sectionId" @select="closeNavigation" />
      </ElDrawer>
      <main class="admin-app-main" :class="{ 'public-entry': route.meta.public }">
        <nav
          v-if="section && !route.meta.public"
          class="admin-breadcrumb"
          :aria-label="t('面包屑')"
        >
          <RouterLink to="/">{{ t('管理控制台') }}</RouterLink
          ><span>/</span>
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
