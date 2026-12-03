import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

export const importStateLabels = computed<Record<components['schemas']['ImportState'], string>>(
  () => ({
    uploading: t('等待上传'),
    uploaded: t('等待校验'),
    validating: t('校验中'),
    ready: t('可发布'),
    published: t('已发布'),
    failed: t('导入失败'),
    expired: t('已过期'),
    discarded: t('已丢弃'),
  }),
)

export const auditActionLabels = computed<
  Record<components['schemas']['MaintenanceAuditEvent']['action'], string>
>(() => ({
  learning_metadata_updated: t('更新学习元数据'),
  upload_created: t('创建导入'),
  upload_received: t('接收题包'),
  import_ready: t('校验通过'),
  import_failed: t('导入失败'),
  import_discarded: t('丢弃候选'),
  import_expired: t('导入过期'),
  published: t('发布版本'),
  disabled: t('下架题目'),
  restored: t('恢复题目'),
  authority_bootstrap: t('初始化维护权限'),
  authority_grant: t('授予维护权限'),
  authority_revoke: t('撤销维护权限'),
  authority_enable: t('启用账号'),
  authority_disable: t('停用账号'),
}))

export const importFailureLabels = computed<Record<components['schemas']['ImportFailure'], string>>(
  () => ({
    invalid_archive: t('ZIP 题包结构无效。'),
    invalid_manifest: t('题包清单 problem.json 缺失或格式无效。'),
    invalid_data: t('题包中的题面、样例或测试数据无效。'),
    digest_mismatch: t('收到的题包内容与登记的摘要不一致。'),
    policy_rejected: t('题包内容超出导入限制。'),
    upload_interrupted: t('题包上传中断。'),
    upload_deadline: t('题包上传超时。'),
    validation_deadline: t('题包校验超时。'),
    validation_unavailable: t('题包校验服务不可用。'),
    storage_unavailable: t('题包暂时无法保存。'),
    authority_revoked: t('导入账号的题目维护权限已撤销。'),
    expired: t('该导入记录已过期。'),
  }),
)

export const diagnosticMethods = computed(
  () =>
    ({
      optimization: t('公开样例优化对照'),
      ubsan: t('公开样例 UBSan'),
      differential: t('有界对拍'),
      boundary: t('边界测量'),
    }) satisfies Record<components['schemas']['DiagnosticObservationCount']['method'], string>,
)
