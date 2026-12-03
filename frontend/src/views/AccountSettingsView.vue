<script setup lang="ts">
import { ref, watch } from 'vue'
import {
  ElMessage,
  ElUpload,
  type UploadInstance,
  type UploadProps,
  type UploadRequestOptions,
} from 'element-plus'
import 'element-plus/es/components/upload/style/css'
import { api } from '../api/client'
import { csrfHeaders, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import AccountAvatar from '../components/AccountAvatar.vue'
import AccountEmailSecurity from '../components/AccountEmailSecurity.vue'
import LoginPrompt from '../components/LoginPrompt.vue'
import NicknameEditor from '../components/NicknameEditor.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'

const { user, refresh } = useSession()
const busy = ref(false)
const avatarUpload = ref<UploadInstance>()
const avatarTypes = ['image/png', 'image/jpeg', 'image/webp']
const signature = ref('')
watch(
  () => user.value?.signature,
  (value) => {
    signature.value = value ?? ''
  },
  { immediate: true },
)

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

const validateAvatar: UploadProps['beforeUpload'] = (file) => {
  if (file.size <= 2 * 1024 * 1024 && avatarTypes.includes(file.type)) return true
  showActionError(t('请选择 2 MiB 以内的 PNG、JPEG 或 WebP 图片。'))
  return false
}

function upload({ file }: UploadRequestOptions) {
  return save(async () => {
    unwrap(
      await api.PUT('/api/v1/auth/me/avatar', {
        headers: { ...csrfHeaders(), 'Content-Type': file.type },
        body: file as unknown as string,
        bodySerializer: () => file,
      }),
    )
  }, t('头像已更新'))
}

function privacy(profile_private: boolean) {
  return save(async () => {
    unwrap(
      await api.PUT('/api/v1/auth/me/privacy', {
        headers: csrfHeaders(),
        body: { profile_private },
      }),
    )
  }, t('主页可见性已更新'))
}

function saveSignature() {
  return save(async () => {
    const updated = unwrap(
      await api.PUT('/api/v1/auth/me/signature', {
        headers: csrfHeaders(),
        body: { signature: signature.value.trim() || null },
      }),
    )
    signature.value = updated.signature ?? ''
  }, t('个性签名已保存'))
}
</script>

<template>
  <div class="account-settings">
    <PageHeading :title="t('账户设置')">
      <RouterLink
        v-if="user"
        v-slot="{ href, navigate }"
        :to="{ name: 'profile', params: { username: user.username } }"
        custom
      >
        <el-button tag="a" :href="href" @click="navigate">{{ t('查看个人主页') }}</el-button>
      </RouterLink>
    </PageHeading>
    <LoginPrompt v-if="!user">{{ t('登录后管理账户设置') }}</LoginPrompt>
    <div v-else class="settings-grid">
      <PanelCard :title="t('基本资料与头像')">
        <div class="identity-line">
          <AccountAvatar :username="user.username" class="settings-avatar" />
          <div>
            <strong>{{ user.nickname ?? user.username }}</strong>
            <p class="muted">@{{ user.username }}</p>
          </div>
        </div>
        <div class="avatar-actions">
          <ElUpload
            ref="avatarUpload"
            :accept="avatarTypes.join(',')"
            :show-file-list="false"
            :disabled="busy"
            :before-upload="validateAvatar"
            :http-request="upload"
            :on-success="() => avatarUpload?.clearFiles()"
          >
            <el-button tag="span" :disabled="busy">{{ t('上传头像') }}</el-button>
          </ElUpload>
          <small class="muted">{{ t('PNG、JPEG 或 WebP，最大 2 MiB。') }}</small>
        </div>
        <section class="settings-section">
          <NicknameEditor :key="user.id" />
        </section>
        <section class="settings-section">
          <form class="signature-form" @submit.prevent="saveSignature">
            <label for="account-signature">{{ t('个性签名') }}</label>
            <el-input
              id="account-signature"
              v-model="signature"
              :aria-label="t('个性签名')"
              :placeholder="t('写一句介绍自己的话')"
              :disabled="busy"
              maxlength="160"
              show-word-limit
            />
            <small class="muted">{{ t('主页公开时，签名也会显示在排行榜。') }}</small>
            <el-button type="primary" native-type="submit" :disabled="busy">{{
              t('保存签名')
            }}</el-button>
          </form>
        </section>
      </PanelCard>
      <PanelCard :title="t('隐私与安全')">
        <div class="privacy-row">
          <h3>{{ t('主页可见性') }}</h3>
          <div class="privacy-control">
            <span>{{ user.profile_private ? t('私密主页') : t('公开主页') }}</span>
            <el-switch
              :model-value="!!user.profile_private"
              :disabled="busy"
              :aria-label="t('私密主页')"
              @change="privacy($event === true)"
            />
          </div>
        </div>
        <p class="privacy-help muted">
          {{ t('开启私密主页后，仅你和站点管理员可以查看个人资料。') }}
        </p>
        <AccountEmailSecurity :key="user.id" :email="user.email" />
      </PanelCard>
    </div>
  </div>
</template>

<style scoped>
.account-settings {
  max-width: 64rem;
  margin-inline: auto;
}
.settings-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 22rem), 1fr));
  gap: 1rem;
}
.identity-line,
.privacy-row,
.privacy-control {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}
.identity-line {
  overflow-wrap: anywhere;
}
.identity-line p {
  margin: 0.25rem 0 0;
}
.settings-avatar {
  --avatar-size: 3.5rem;
  font-size: 1.5rem;
}
.avatar-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.75rem;
  margin-top: 1rem;
}
.avatar-actions :deep(.el-upload:focus-visible .el-button) {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}
.privacy-row {
  flex-wrap: wrap;
  justify-content: space-between;
}
.privacy-control {
  color: var(--el-text-color-regular);
  font-size: var(--el-font-size-base);
}
.privacy-help {
  margin: 0.25rem 0 0;
  font-size: var(--el-font-size-base);
}
.settings-section {
  border-top: 1px solid var(--el-border-color);
  margin-top: 1rem;
  padding-top: 1rem;
}
h3 {
  margin: 0;
  color: var(--el-text-color-primary);
  font-size: var(--el-font-size-base);
  font-weight: 650;
}
.signature-form {
  display: grid;
  gap: 0.5rem;
}
.signature-form label {
  font-size: var(--el-font-size-base);
  font-weight: 650;
}
.signature-form .el-button {
  justify-self: start;
}
</style>
