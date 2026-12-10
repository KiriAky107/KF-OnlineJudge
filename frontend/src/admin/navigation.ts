import { t } from '../i18n/index.ts'
import { computed } from 'vue'
export const adminGroups = computed(() => [
  {
    title: t('概览'),
    sections: [
      { id: 'overview', title: t('概览'), icon: 'monitor' },
      { id: 'telemetry', title: t('数据与日志'), icon: 'rankings' },
    ],
  },
  {
    title: t('用户与权限'),
    sections: [{ id: 'users', title: t('用户管理'), icon: 'teams' }],
  },
  {
    title: t('题库与评测'),
    sections: [
      { id: 'problems', title: t('题目管理'), icon: 'problems' },
      { id: 'problem-difficulties', title: t('难度档位'), icon: 'rankings' },
      { id: 'submissions', title: t('提交重评'), icon: 'submissions' },
      { id: 'judges', title: t('判题节点'), icon: 'connection' },
    ],
  },
  {
    title: t('比赛与训练'),
    sections: [
      { id: 'contests', title: t('比赛管理'), icon: 'contests' },
      { id: 'trainings', title: t('官方训练集'), icon: 'trainings' },
      { id: 'learning-observations', title: t('学习观察'), icon: 'rankings' },
    ],
  },
  {
    title: t('社区与公告'),
    sections: [
      { id: 'skill-reviews', title: t('技能审核'), icon: 'trainings' },
      { id: 'skill-reports', title: t('技能举报'), icon: 'trainings' },
      { id: 'notices', title: t('站点公告'), icon: 'bell' },
    ],
  },
  {
    title: t('系统设置'),
    sections: [
      { id: 'carousel', title: t('首页轮播图'), icon: 'picture' },
      { id: 'settings', title: t('系统设置'), icon: 'settings' },
    ],
  },
])
export const adminSections = computed(() => adminGroups.value.flatMap((group) => group.sections))
