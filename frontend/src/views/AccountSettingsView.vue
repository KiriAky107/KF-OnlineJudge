<script setup lang="ts">
import FilePicker from '../components/FilePicker.vue'
import { t } from '../i18n'
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api/client'
import { csrfHeaders, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { showActionError } from '../lib/actionError'
import AccountAvatar from '../components/AccountAvatar.vue'
import LoginPrompt from '../components/LoginPrompt.vue'
import NicknameEditor from '../components/NicknameEditor.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'

const { user, refresh } = useSession()
const oldPassword = ref('')
const newPassword = ref('')
const busy = ref(false)

async function save(action: () => Promise<void>, message: string) {
  if (busy.value) return
  busy.value = true
  try {
    await action()
    await refresh()
    ElMessage.success(message)
  } catch (cause) {
    showActionError(cause)
  } finally {
    busy.value = false
  }
}
function upload(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  void save(async () => {
    if (
      file.size > 2 * 1024 * 1024 ||
      !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)
    )
      throw new Error(t('请选择 2 MiB 以内的 PNG、JPEG 或 WebP 图片。'))
    unwrap(
      await api.PUT('/api/v1/auth/me/avatar', {
        headers: { ...csrfHeaders(), 'Content-Type': file.type },
        body: file as unknown as string,
        bodySerializer: () => file,
      }),
    )
  }, t('头像已更新'))
}
function privacy() {
  return save(async () => {
    unwrap(
      await api.PUT('/api/v1/auth/me/privacy', {
        headers: csrfHeaders(),
        body: { profile_private: !user.value?.profile_private },
      }),
    )
  }, t('主页可见性已更新'))
}
function password() {
  return save(async () => {
    unwrap(
      await api.PUT('/api/v1/auth/me/password', {
        headers: csrfHeaders(),
        body: { old_password: oldPassword.value, new_password: newPassword.value },
      }),
    )
    oldPassword.value = newPassword.value = ''
  }, t('密码已修改，当前会话已刷新'))
}
</script>
<template>
  <PageHeading :title="t('账户设置')" />
  <LoginPrompt v-if="!user">{{ t('登录后管理账户设置') }}</LoginPrompt>
  <div v-else class="settings-grid">
    <PanelCard :title="t('个人资料')">
      <div class="identity-line">
        <AccountAvatar :username="user.username" class="settings-avatar" />
        <div>
          <strong>{{ user.nickname ?? user.username }}</strong>
          <p class="muted">@{{ user.username }}</p>
        </div>
      </div>
      <FilePicker
        class="upload-label"
        :label="t('上传头像')"
        accept="image/png,image/jpeg,image/webp"
        :disabled="busy"
        @change="upload"
      />
      <small class="muted">{{ t('PNG、JPEG 或 WebP，最大 2 MiB。') }}</small>
      <div class="setting-row"><NicknameEditor :key="user.id" /></div>
    </PanelCard>
    <PanelCard :title="t('主页可见性')">
      <div class="setting-row">
        <strong>{{ user.profile_private ? t('私密主页') : t('公开主页') }}</strong>
        <el-switch
          :model-value="!!user.profile_private"
          :disabled="busy"
          :aria-label="t('私密主页')"
          @change="privacy"
        />
      </div>
      <p class="muted">{{ t('开启私密主页后，仅你和站点管理员可以查看个人资料。') }}</p>
      <RouterLink class="text-link" :to="'/users/' + user.username">{{
        t('查看个人主页')
      }}</RouterLink>
    </PanelCard>
    <PanelCard :title="t('修改密码')">
      <form class="password-form" @submit.prevent="password">
        <label
          >{{ t('当前密码')
          }}<input
            v-model="oldPassword"
            type="password"
            autocomplete="current-password"
            required
            maxlength="128"
        /></label>
        <label
          >{{ t('新密码')
          }}<input
            v-model="newPassword"
            type="password"
            autocomplete="new-password"
            minlength="8"
            maxlength="128"
            required
            :placeholder="t('8 至 128 个字符')"
        /></label>
        <el-button type="primary" native-type="submit" :loading="busy">{{
          t('保存新密码')
        }}</el-button>
      </form>
    </PanelCard>
  </div>
</template>
<style scoped>
.settings-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 300px), 1fr));
  gap: 1rem;
  align-items: start;
}
.identity-line,
.setting-row {
  display: flex;
  gap: 1rem;
  align-items: center;
}
.identity-line p {
  margin: 0.25rem 0;
}
.settings-avatar {
  --avatar-size: 3.5rem;
  font-size: 1.5rem;
}
.password-form,
.password-form label {
  display: grid;
  gap: 0.5rem;
}
.upload-label,
.setting-row {
  margin: 1rem 0 0.5rem;
}
.password-form {
  gap: 1rem;
}
.password-form input {
  color: inherit;
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color);
  padding: 0.65rem;
  border-radius: 6px;
}
.password-form button {
  justify-self: start;
}
</style>
