<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import {
  ElMessage,
  ElUpload,
  type FormInstance,
  type FormRules,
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
import LoginPrompt from '../components/LoginPrompt.vue'
import NicknameEditor from '../components/NicknameEditor.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'

const { user, refresh } = useSession()
const busy = ref(false)
const avatarUpload = ref<UploadInstance>()
const avatarTypes = ['image/png', 'image/jpeg', 'image/webp']
const passwordForm = ref<FormInstance>()
const passwords = reactive({ old_password: '', new_password: '' })
const passwordRules = computed<FormRules<typeof passwords>>(() => ({
  old_password: [{ required: true, message: t('请输入当前密码') }],
  new_password: [{ required: true, min: 8, max: 128, message: t('请输入 8 至 128 位密码') }],
}))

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

function password() {
  const form = passwordForm.value!
  void form.validate((valid) => {
    if (!valid) return
    return save(async () => {
      unwrap(
        await api.PUT('/api/v1/auth/me/password', {
          headers: csrfHeaders(),
          body: { ...passwords },
        }),
      )
      form.resetFields()
    }, t('密码已修改，当前会话已刷新'))
  })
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
        <section class="settings-section">
          <h3>{{ t('修改密码') }}</h3>
          <el-form
            ref="passwordForm"
            :model="passwords"
            :rules="passwordRules"
            :validate-on-rule-change="false"
            :disabled="busy"
            label-position="top"
            @submit.prevent="password"
          >
            <el-form-item :label="t('当前密码')" prop="old_password">
              <el-input
                v-model="passwords.old_password"
                type="password"
                autocomplete="current-password"
                maxlength="128"
                :validate-event="false"
                @input="passwordForm?.clearValidate('old_password')"
              />
            </el-form-item>
            <el-form-item :label="t('新密码')" prop="new_password">
              <el-input
                v-model="passwords.new_password"
                type="password"
                autocomplete="new-password"
                maxlength="128"
                :placeholder="t('8 至 128 个字符')"
                :validate-event="false"
                @input="passwordForm?.clearValidate('new_password')"
              />
            </el-form-item>
            <el-button type="primary" native-type="submit" :disabled="busy">{{
              t('保存新密码')
            }}</el-button>
          </el-form>
        </section>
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
.settings-section h3 {
  margin-bottom: 0.75rem;
}
</style>
