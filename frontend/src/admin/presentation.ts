import type { components } from '../api/generated/schema'

export const importStateLabels: Record<components['schemas']['ImportState'], string> = {
  uploading: '等待上传',
  uploaded: '等待校验',
  validating: '校验中',
  ready: '可发布',
  published: '已发布',
  failed: '导入失败',
  expired: '已过期',
  discarded: '已丢弃',
}

export const auditActionLabels: Record<
  components['schemas']['MaintenanceAuditEvent']['action'],
  string
> = {
  learning_metadata_updated: '更新学习元数据',
  upload_created: '创建导入',
  upload_received: '接收题包',
  import_ready: '校验通过',
  import_failed: '导入失败',
  import_discarded: '丢弃候选',
  import_expired: '导入过期',
  published: '发布版本',
  disabled: '下架题目',
  restored: '恢复题目',
  authority_bootstrap: '初始化维护权限',
  authority_grant: '授予维护权限',
  authority_revoke: '撤销维护权限',
  authority_enable: '启用账号',
  authority_disable: '停用账号',
}

export const importFailureLabels: Record<components['schemas']['ImportFailure'], string> = {
  invalid_archive: 'ZIP 题包结构无效。',
  invalid_manifest: '题包清单 problem.json 缺失或格式无效。',
  invalid_data: '题包中的题面、样例或测试数据无效。',
  digest_mismatch: '收到的题包内容与登记的摘要不一致。',
  policy_rejected: '题包内容超出导入限制。',
  upload_interrupted: '题包上传中断。',
  upload_deadline: '题包上传超时。',
  validation_deadline: '题包校验超时。',
  validation_unavailable: '题包校验服务不可用。',
  storage_unavailable: '题包暂时无法保存。',
  authority_revoked: '导入账号的题目维护权限已撤销。',
  expired: '该导入记录已过期。',
}

export const diagnosticMethods = {
  optimization: '公开样例优化对照',
  ubsan: '公开样例 UBSan',
  differential: '有界对拍',
  boundary: '边界测量',
} satisfies Record<components['schemas']['DiagnosticObservationCount']['method'], string>
