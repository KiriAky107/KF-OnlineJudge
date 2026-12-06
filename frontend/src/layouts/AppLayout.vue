<script setup lang="ts">
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElDrawer, ElTooltip } from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import 'element-plus/es/components/tooltip/style/css'
import { useRoute } from 'vue-router'
import NotificationBell from '../components/NotificationBell.vue'
import LocaleToggle from '../components/LocaleToggle.vue'
import ThemeToggle from '../components/ThemeToggle.vue'
import UiIcon from '../components/UiIcon.vue'
import FloatingAssistant from '../components/FloatingAssistant.vue'
import { siteBranding, siteLogo, siteName } from '../composables/useSiteBranding'
import { provideContestAgentAccess } from '../composables/useContestAgentAccess'
import { useSession } from '../composables/useSession'
import { assistantPageContext, assistantRouteName } from '../lib/assistantNavigation'
const { user } = useSession()
const { blocked: contestBlocked, checking: contestChecking } = provideContestAgentAccess()
const assistantUnavailable = computed(() => contestBlocked.value || contestChecking.value)
const assistantPauseMessage = computed(() => t('比赛进行中，学习助手已暂停使用'))
const route = useRoute()
const copyright = computed(() => siteBranding.value?.footer_copyright || `© 2026 ${siteName.value}`)
const mobileOpen = ref(false)
const desktopNavigation = window.matchMedia('(min-width: 1200px)')
function closeMobile() {
  mobileOpen.value = false
}
onMounted(() => desktopNavigation.addEventListener('change', closeMobile))
onUnmounted(() => desktopNavigation.removeEventListener('change', closeMobile))
const aboutMenu = ref<HTMLDetailsElement>()
const accountMenu = ref<HTMLDetailsElement>()
function closeAbout() {
  if (aboutMenu.value) aboutMenu.value.open = false
}
function closeAccount() {
  if (accountMenu.value) accountMenu.value.open = false
}
function dismissAccount() {
  closeAccount()
  accountMenu.value?.querySelector('summary')?.focus()
}
function closeAccountOutside(event: PointerEvent) {
  if (accountMenu.value?.open && !event.composedPath().includes(accountMenu.value)) closeAccount()
}
onMounted(() => document.addEventListener('pointerdown', closeAccountOutside))
onUnmounted(() => document.removeEventListener('pointerdown', closeAccountOutside))
watch(
  () => route.fullPath,
  () => {
    closeAbout()
    closeAccount()
    closeMobile()
  },
)
const links = computed(() => [
  { to: '/', label: t('首页'), icon: 'home' },
  { to: '/problems', label: t('题库'), icon: 'problems' },
  { to: '/trainings', label: t('训练'), icon: 'trainings' },
  {
    to: '/trainings/assistant',
    label: t('学习助手'),
    icon: 'assistant',
    disabled: assistantUnavailable.value,
  },
  { to: '/contests', label: t('比赛'), icon: 'contests' },
  { to: '/submissions', label: t('评测'), icon: 'submissions' },
  { to: '/rankings', label: t('排名'), icon: 'rankings' },
  { to: '/discussions', label: t('讨论'), icon: 'discussions' },
  { to: '/teams', label: t('团队'), icon: 'teams' },
])
const aboutLinks = computed(() => [
  { to: '/about', label: t('简介') },
  { to: '/about/developers', label: t('开发者') },
])
const accountLinks = computed(() => [
  {
    to: { name: 'profile', params: { username: user.value?.username } },
    label: t('我的主页'),
  },
  { to: '/submissions', label: t('我的提交') },
  { to: '/account/settings', label: t('账户设置') },
])
const activePath = computed(() => {
  if (route.name === assistantRouteName) return route.path
  const path = route.matched.at(-1)?.aliasOf?.path ?? route.path
  return '/' + path.split('/')[1]
})
const showFloatingAssistant = computed(
  () =>
    route.name !== assistantRouteName &&
    route.name !== 'problem-workspace' &&
    !(route.name === 'training-detail' && route.query.tab === 'problems' && route.query.problem) &&
    !['/login', '/register', '/logout'].includes(route.path),
)
</script>
<template>
  <div class="app-shell">
    <header class="app-header">
      <div class="header-inner">
        <div class="header-navigation">
          <button
            type="button"
            class="mobile-toggle"
            :aria-label="t('导航')"
            :aria-expanded="mobileOpen"
            aria-controls="mobile-navigation"
            aria-haspopup="dialog"
            @click="mobileOpen = true"
          >
            <UiIcon name="menu" />
          </button>
          <RouterLink to="/" class="brand header-brand" :aria-label="t('{0} 首页', siteName)">
            <img :src="siteLogo" alt="" width="158" height="36" />
          </RouterLink>
          <nav class="main-nav" :aria-label="t('主导航')">
            <template v-for="link in links" :key="link.to">
              <ElTooltip
                v-if="link.disabled"
                :disabled="!contestBlocked"
                :content="assistantPauseMessage"
                :trigger="['hover', 'focus']"
              >
                <span class="nav-disabled" role="link" aria-disabled="true" tabindex="0">
                  <UiIcon :name="link.icon" />{{ link.label }}
                </span>
              </ElTooltip>
              <RouterLink v-else :to="link.to" :class="{ active: activePath === link.to }">
                <UiIcon :name="link.icon" />{{ link.label }}
              </RouterLink>
            </template>
            <details ref="aboutMenu" class="about-menu" @keydown.esc.prevent="closeAbout">
              <summary :class="{ active: activePath === '/about' }">
                <UiIcon name="about" /> {{ t('关于') }} <span aria-hidden="true">⌄</span>
              </summary>
              <div class="about-menu-links">
                <RouterLink
                  v-for="link in aboutLinks"
                  :key="link.to"
                  :to="link.to"
                  @click="closeAbout"
                  >{{ link.label }}</RouterLink
                >
              </div>
            </details>
          </nav>
        </div>
        <div class="header-account">
          <LocaleToggle class="desktop-action" />
          <ThemeToggle class="desktop-action" />
          <NotificationBell v-if="user" :key="user.id" />
          <details
            v-if="user"
            ref="accountMenu"
            class="about-menu account-menu"
            @keydown.esc.prevent="dismissAccount"
          >
            <summary :aria-label="t('账号菜单')">
              <AccountAvatar
                :username="user.username"
                :nickname="user.nickname"
                :avatar-id="user.avatar_id"
              />
              <span class="account-name" :title="'@' + user.username">{{
                user.nickname ?? user.username
              }}</span
              ><span aria-hidden="true">⌄</span>
            </summary>
            <div class="about-menu-links">
              <div class="menu-identity">
                <strong>{{ user.nickname ?? user.username }}</strong>
                <small v-if="user.nickname" class="muted">@{{ user.username }}</small>
              </div>
              <RouterLink
                v-for="link in accountLinks"
                :key="link.label"
                :to="link.to"
                @click="closeAccount"
                >{{ link.label }}</RouterLink
              >
              <a v-if="user.capabilities?.problem_maintenance" href="/admin/index.html">{{
                t('后台管理')
              }}</a>
              <RouterLink to="/logout" @click="closeAccount">{{ t('退出登录') }}</RouterLink>
            </div>
          </details>
          <div v-else class="guest-actions">
            <RouterLink class="el-button el-button--small" to="/login">{{ t('登录') }}</RouterLink>
            <RouterLink class="el-button el-button--small el-button--primary" to="/register">{{
              t('注册')
            }}</RouterLink>
          </div>
        </div>
      </div>
    </header>
    <ElDrawer
      id="mobile-navigation"
      v-model="mobileOpen"
      class="mobile-drawer"
      :title="t('主导航')"
      direction="ltr"
      size="min(20rem, calc(100% - 2.5rem))"
      append-to-body
      destroy-on-close
    >
      <template #header>
        <RouterLink
          to="/"
          class="brand header-brand"
          :aria-label="t('{0} 首页', siteName)"
          @click="closeMobile"
        >
          <img :src="siteLogo" alt="" width="158" height="36" />
        </RouterLink>
      </template>

      <nav class="drawer-nav" :aria-label="t('主导航')">
        <template v-for="link in links" :key="link.to">
          <ElTooltip
            v-if="link.disabled"
            :disabled="!contestBlocked"
            :content="assistantPauseMessage"
            :trigger="['hover', 'focus']"
            :teleported="false"
          >
            <span class="nav-disabled" role="link" aria-disabled="true" tabindex="0">
              <UiIcon :name="link.icon" />{{ link.label }}
            </span>
          </ElTooltip>
          <RouterLink
            v-else
            :to="link.to"
            :class="{ active: activePath === link.to }"
            @click="closeMobile"
          >
            <UiIcon :name="link.icon" />{{ link.label }}
          </RouterLink>
        </template>
        <details class="drawer-about">
          <summary :class="{ active: activePath === '/about' }">
            <UiIcon name="about" />{{ t('关于') }}<UiIcon name="down" class="drawer-chevron" />
          </summary>
          <div class="drawer-subnav">
            <RouterLink
              v-for="link in aboutLinks"
              :key="link.to"
              :to="link.to"
              @click="closeMobile"
            >
              {{ link.label }}
            </RouterLink>
          </div>
        </details>
      </nav>

      <div class="drawer-preferences">
        <LocaleToggle />
        <ThemeToggle />
      </div>
    </ElDrawer>
    <main
      id="main-content"
      class="app-main"
      :class="{ 'app-main--assistant': route.name === assistantRouteName }"
    >
      <slot />
    </main>
    <FloatingAssistant v-if="showFloatingAssistant" :page-context="assistantPageContext(route)" />
    <footer class="app-footer">
      <div class="footer-inner">
        <div class="footer-brand">
          <strong>{{ siteName }}</strong>
          <p v-if="siteBranding?.site_subtitle">{{ siteBranding.site_subtitle }}</p>
        </div>
        <div>
          <h3>{{ t('开始练习') }}</h3>
          <RouterLink to="/problems">{{ t('浏览题库') }}</RouterLink
          ><RouterLink to="/trainings">{{ t('专题训练') }}</RouterLink
          ><RouterLink to="/contests">{{ t('参加比赛') }}</RouterLink>
        </div>
        <div>
          <h3>{{ t('交流与成长') }}</h3>
          <RouterLink to="/discussions">{{ t('讨论社区') }}</RouterLink
          ><RouterLink to="/rankings">{{ t('过题排行榜') }}</RouterLink
          ><RouterLink to="/teams/create">{{ t('创建团队') }}</RouterLink>
        </div>
        <div>
          <h3>{{ t('平台') }}</h3>
          <RouterLink to="/about">{{ t('关于 {0}', siteName) }}</RouterLink
          ><RouterLink to="/about/developers">{{ t('开发者') }}</RouterLink
          ><RouterLink to="/about/developers#system">{{ t('系统状态') }}</RouterLink
          ><a href="/admin/index.html">{{ t('管理入口') }}</a>
        </div>
      </div>
      <div class="footer-bottom">
        <span>{{ copyright }}</span>
        <a
          v-if="siteBranding?.icp_number"
          href="https://beian.miit.gov.cn/"
          target="_blank"
          rel="noopener noreferrer"
        >
          {{ siteBranding.icp_number }}
        </a>
        <span v-if="siteBranding?.police_filing_number" class="police-filing">
          <img src="/images/police-beian.png" alt="" width="16" height="17" />
          <a
            v-if="siteBranding.police_filing_url"
            :href="siteBranding.police_filing_url"
            target="_blank"
            rel="noopener noreferrer"
          >
            {{ siteBranding.police_filing_number }}
          </a>
          <span v-else>{{ siteBranding.police_filing_number }}</span>
        </span>
        <span v-if="siteBranding?.footer_note" class="footer-note">{{
          siteBranding.footer_note
        }}</span>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.header-inner {
  width: min(100% - 32px, 1760px);
  margin-inline: auto;
  display: flex;
  align-items: center;
  gap: clamp(12px, 1.25vw, 20px);
  min-height: 58px;
}
.header-navigation,
.main-nav,
.header-account {
  display: flex;
  align-items: center;
}
.header-navigation {
  gap: clamp(12px, 1.4vw, 22px);
}
.header-brand {
  flex: none;
}
.header-brand img {
  display: block;
  width: auto;
  max-width: clamp(126px, 11vw, 180px);
  height: 36px;
  object-fit: contain;
  object-position: left center;
}
.footer-bottom {
  align-items: center;
  justify-content: center;
  gap: 8px 24px;
  line-height: 1.5;
  text-align: center;
}
.footer-bottom a {
  color: inherit;
  text-decoration: underline;
  text-underline-offset: 2px;
}
.police-filing {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.police-filing img {
  flex: none;
  object-fit: contain;
}
.footer-note {
  white-space: pre-line;
  overflow-wrap: anywhere;
}
.main-nav {
  gap: 3px;
}
.header-account {
  flex: none;
  gap: 8px;
  margin-inline-start: auto;
  padding-inline-start: clamp(12px, 1.4vw, 22px);
  border-inline-start: 1px solid var(--line);
}
.guest-actions {
  display: flex;
  gap: 6px;
}
.guest-actions .el-button {
  min-height: 34px;
  margin: 0;
  border-radius: 8px;
  padding-inline: clamp(9px, 1vw, 14px);
}
.main-nav > :is(a, .nav-disabled),
.about-menu summary {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px clamp(6px, 0.5vw, 10px);
  border-radius: 8px;
  color: var(--secondary-ink);
  font-size: 13px;
  white-space: nowrap;
}
.main-nav > a.active,
.main-nav > a:hover,
.about-menu summary.active,
.about-menu summary:hover,
.about-menu[open] summary {
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.main-nav > a.active {
  font-weight: 650;
}
.about-menu {
  position: relative;
}
.about-menu summary,
.drawer-about summary {
  list-style: none;
  cursor: pointer;
}
.about-menu summary::-webkit-details-marker,
.drawer-about summary::-webkit-details-marker {
  display: none;
}
.about-menu-links {
  position: absolute;
  inset-inline-end: 0;
  top: calc(100% + 8px);
  min-width: 140px;
  padding: 6px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  box-shadow: 0 8px 24px #263d5d18;
  z-index: 101;
}
.about-menu-links a {
  display: block;
  padding: 10px 14px;
  border-radius: 6px;
  color: var(--body-ink);
  font-size: 13px;
  white-space: nowrap;
}
.account-menu .about-menu-links {
  width: 11rem;
}
.menu-identity {
  display: grid;
  gap: 2px;
  padding: 8px 14px;
  margin-bottom: 4px;
  border-bottom: 1px solid var(--line);
  overflow-wrap: anywhere;
}
.account-name {
  max-width: 7rem;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mobile-toggle {
  display: none;
}
:global(.mobile-drawer) {
  --el-drawer-padding-primary: 16px;
}
:global(.mobile-drawer .el-drawer__header) {
  margin: 0;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--line);
}
:global(.mobile-drawer .el-drawer__close-btn) {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
}
:global(.mobile-drawer .el-drawer__body) {
  overscroll-behavior: contain;
}
.drawer-nav {
  display: grid;
  gap: 3px;
}
.drawer-nav :is(a, .nav-disabled),
.drawer-about summary {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 44px;
  padding: 8px 12px;
  border-radius: 8px;
  color: var(--secondary-ink);
  font-size: 14px;
}
.drawer-nav .el-icon {
  font-size: 16px;
}
.nav-disabled[aria-disabled='true'] {
  color: var(--muted);
  cursor: not-allowed;
}
.drawer-chevron {
  margin-inline-start: auto;
}
.drawer-about[open] .drawer-chevron {
  transform: rotate(180deg);
}
.drawer-subnav {
  margin: 4px 0 0 20px;
  padding-inline-start: 10px;
  border-inline-start: 1px solid var(--line);
}
.drawer-preferences {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
  display: flex;
  align-items: center;
  gap: 12px;
}
.drawer-preferences :is(.locale-toggle, .theme-toggle) {
  min-height: 44px;
}
.drawer-preferences .theme-toggle {
  width: 44px;
}
.about-menu-links a:hover,
.about-menu-links a[aria-current='page'],
.drawer-nav a:hover,
.drawer-nav a[aria-current='page'],
.drawer-nav .active,
.drawer-about summary:hover {
  background: var(--accent-bg);
  color: var(--accent-ink);
}
:where(
  .main-nav a,
  .about-menu summary,
  .mobile-drawer a,
  .nav-disabled,
  .drawer-about summary,
  .mobile-toggle
):focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 2px;
}
@media (1200px <= width < 1440px) {
  .main-nav .el-icon {
    display: none;
  }
  .account-name {
    max-width: 6rem;
  }
}
@media (width < 1200px) {
  .main-nav,
  .header-account > .desktop-action,
  .account-name {
    display: none;
  }
  .account-menu summary {
    min-height: 44px;
    padding: 4px 6px;
  }
  .header-account {
    gap: 4px;
    padding-inline-start: 8px;
  }
  .header-account :deep(.notification-bell summary) {
    width: 40px;
    height: 44px;
  }
  .mobile-toggle {
    display: grid;
    place-items: center;
    width: 44px;
    height: 44px;
    padding: 0;
    border: 1px solid var(--line);
    border-radius: 8px;
    background: var(--surface);
    color: var(--secondary-ink);
    font-size: 20px;
  }
  .mobile-toggle:hover {
    background: var(--accent-bg);
    color: var(--accent-ink);
  }
}
@media (width < 430px) {
  .header-inner {
    width: calc(100% - 24px);
    gap: 8px;
  }
  .header-navigation {
    gap: 8px;
  }
}
</style>
