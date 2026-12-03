export const adminGroups = [
  { title: '概览', sections: [{ id: 'overview', title: '概览', icon: 'monitor' }] },
  {
    title: '用户与权限',
    sections: [
      { id: 'accounts', title: '账号与权限管理', icon: 'teams' },
      { id: 'users', title: '批量账号管理', icon: 'teams' },
    ],
  },
  {
    title: '题库与评测',
    sections: [
      { id: 'problems', title: '题目管理', icon: 'problems' },
      { id: 'problem-difficulties', title: '难度档位', icon: 'rankings' },
      { id: 'submissions', title: '提交重评', icon: 'submissions' },
      { id: 'judges', title: '判题节点', icon: 'connection' },
    ],
  },
  {
    title: '比赛与训练',
    sections: [
      { id: 'contests', title: '比赛管理', icon: 'contests' },
      { id: 'learning-observations', title: '学习观察', icon: 'rankings' },
    ],
  },
  {
    title: '社区与公告',
    sections: [
      { id: 'skill-reviews', title: '技能审核', icon: 'trainings' },
      { id: 'skill-reports', title: '技能举报', icon: 'trainings' },
      { id: 'notices', title: '站点公告', icon: 'bell' },
    ],
  },
  {
    title: '系统设置',
    sections: [
      { id: 'carousel', title: '首页轮播图', icon: 'picture' },
      { id: 'settings', title: '注册邮件设置', icon: 'settings' },
    ],
  },
]
export const adminSections = adminGroups.flatMap((group) => group.sections)
