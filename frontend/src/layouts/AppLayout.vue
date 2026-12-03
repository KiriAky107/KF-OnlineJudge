<script setup lang="ts">
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import NotificationBell from '../components/NotificationBell.vue'
import LocaleToggle from '../components/LocaleToggle.vue'
import ThemeToggle from '../components/ThemeToggle.vue'
import UiIcon from '../components/UiIcon.vue'
import FloatingAssistant from '../components/FloatingAssistant.vue'
import { useSession } from '../composables/useSession'
import { assistantRouteName } from '../lib/assistantNavigation'
const { user, refresh } = useSession()
onMounted(() => {
  void refresh().catch(() => {})
})
const route = useRoute()
const mobileOpen = ref(false)
const aboutMenu = ref<HTMLDetailsElement>()
const accountMenu = ref<HTMLDetailsElement>()
function closeAbout() {
  if (aboutMenu.value) aboutMenu.value.open = false
}
function closeAccount() {
  if (accountMenu.value) accountMenu.value.open = false
}
watch(
  () => route.fullPath,
  () => {
    closeAbout()
    closeAccount()
    mobileOpen.value = false
  },
)
const links = computed(() => [
  { to: '/', label: t('首页'), icon: 'home' },
  { to: '/problems', label: t('题库'), icon: 'problems' },
  { to: '/trainings', label: t('训练'), icon: 'trainings' },
  { to: '/trainings/assistant', label: t('学习助手'), icon: 'assistant' },
  { to: '/contests', label: t('比赛'), icon: 'contests' },
  { to: '/submissions', label: t('评测'), icon: 'submissions' },
  { to: '/rankings', label: t('排名'), icon: 'rankings' },
  { to: '/discussions', label: t('讨论'), icon: 'discussions' },
  { to: '/teams', label: t('团队'), icon: 'teams' },
])
const activePath = computed(() =>
  route.name === assistantRouteName ? route.path : '/' + route.path.split('/')[1],
)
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
        <RouterLink to="/" class="brand" :aria-label="t('KF OnlineJudge 首页')"
          ><span class="brand-mark">KF<span class="brand-dot">.</span></span
          ><span class="brand-name">OnlineJudge</span></RouterLink
        >
        <button
          class="mobile-toggle"
          :aria-expanded="mobileOpen"
          aria-controls="main-navigation"
          @click="mobileOpen = !mobileOpen"
        >
          <UiIcon name="problems" /> {{ t('导航') }}
        </button>
        <nav
          id="main-navigation"
          class="main-nav"
          :class="{ 'mobile-open': mobileOpen }"
          :aria-label="t('主导航')"
        >
          <RouterLink
            v-for="link in links"
            :key="link.to"
            :to="link.to"
            :class="{ active: activePath === link.to }"
            @click="mobileOpen = false"
            ><UiIcon :name="link.icon" />{{ link.label }}</RouterLink
          >
          <details ref="aboutMenu" class="about-menu" @keydown.esc.prevent="closeAbout">
            <summary :class="{ active: activePath === '/about' }">
              <UiIcon name="about" /> {{ t('关于') }} <span aria-hidden="true">⌄</span>
            </summary>
            <div class="about-menu-links">
              <RouterLink
                to="/about"
                :aria-current="route.path === '/about' ? 'page' : undefined"
                @click="closeAbout"
                >{{ t('简介') }}</RouterLink
              >
              <RouterLink
                to="/about/developers"
                :aria-current="route.path === '/about/developers' ? 'page' : undefined"
                @click="closeAbout"
                >{{ t('开发者') }}</RouterLink
              >
            </div>
          </details>
        </nav>
        <div class="header-account">
          <LocaleToggle />
          <ThemeToggle />
          <NotificationBell v-if="user" :key="user.id" />
          <details
            v-if="user"
            ref="accountMenu"
            class="about-menu"
            @keydown.esc.prevent="closeAccount"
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
            <div class="about-menu-links account-links">
              <small v-if="user.nickname" class="muted">@{{ user.username }}</small>
              <RouterLink
                :to="{ name: 'profile', params: { username: user.username } }"
                @click="closeAccount"
                >{{ t('个人主页') }}</RouterLink
              >
              <RouterLink to="/account/settings" @click="closeAccount">{{
                t('账户设置')
              }}</RouterLink>
              <a v-if="user.capabilities?.problem_maintenance" href="/admin/index.html">{{
                t('管理控制台')
              }}</a>
              <RouterLink to="/logout" @click="closeAccount">{{ t('退出登录') }}</RouterLink>
            </div>
          </details>
          <RouterLink v-else to="/login"
            ><el-button type="primary" size="small" round>{{ t('登录') }}</el-button></RouterLink
          >
        </div>
      </div>
    </header>
    <main
      id="main-content"
      class="app-main"
      :class="{ 'app-main--assistant': route.name === assistantRouteName }"
    >
      <slot />
    </main>
    <FloatingAssistant v-if="showFloatingAssistant" />
    <footer class="app-footer">
      <div class="footer-inner">
        <div class="footer-brand">
          <span class="brand-mark">KF.</span>
          <template v-if="activePath === '/about'">
            <strong>{{ t('每一次提交，都有新的收获。') }}</strong>
            <p>{{ t('一个面向练习、竞赛与交流的在线评测平台。') }}</p>
          </template>
          <strong v-else>OnlineJudge</strong>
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
          <RouterLink to="/about">{{ t('关于 KF OnlineJudge') }}</RouterLink
          ><RouterLink to="/about/developers">{{ t('开发者') }}</RouterLink
          ><RouterLink to="/about/developers#system">{{ t('系统状态') }}</RouterLink
          ><a href="/admin/index.html">{{ t('管理入口') }}</a>
        </div>
      </div>
      <div class="footer-bottom">
        <span>© 2026 KF OnlineJudge</span>
        <template v-if="activePath === '/about'">
          <span>{{ t('示例数据 · 备案信息待填写') }}</span
          ><span>{{ t('编程 · 练习 · 成长') }}</span>
        </template>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.about-menu {
  position: relative;
  color: var(--secondary-ink);
}
.about-menu summary {
  cursor: pointer;
  list-style: none;
  padding: 7px 9px;
  border-radius: 8px;
  font-size: 13px;
  display: flex;
  gap: 6px;
  align-items: center;
}
.about-menu summary::-webkit-details-marker {
  display: none;
}
.about-menu summary.active,
.about-menu[open] summary {
  background: var(--accent-bg);
  color: var(--blue);
}
.about-menu summary:focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 2px;
}
.about-menu-links {
  position: absolute;
  right: 0;
  top: calc(100% + 8px);
  min-width: 140px;
  padding: 6px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  box-shadow: 0 8px 24px #263d5d18;
  z-index: 101;
}
.main-nav .about-menu-links a,
.account-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: min(21vw, 10rem);
}
.account-links a {
  display: block;
  padding: 10px 14px;
}
.account-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: min(21vw, 10rem);
}
.account-links a {
  border-radius: 6px;
  color: var(--el-text-color-primary);
  white-space: nowrap;
}
.about-menu-links a:hover,
.about-menu-links a[aria-current='page'] {
  background: var(--accent-bg);
  color: var(--blue);
}
</style>
