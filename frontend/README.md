# Frontend（Vue 3 前端工程）

KF-OnlineJudge 前端基于 **Vue 3**、**TypeScript**、**Element Plus** 与 **Vite** 构建，同时包含前台学习/评测站点与独立入口的管理控制台（`/admin/index.html`）。

---

## 目录结构

```text
frontend/src/
├── admin/          # 管理控制台（概览、用户管理、题库、比赛、社区审核、系统设置）
├── api/            # HTTP 客户端、错误映射与 OpenAPI 生成类型（api/generated/）
├── components/     # 可复用 UI 组件（工作台、编辑器、讨论区、图表、导航等）
├── composables/    # 会话、代码草稿、轮询、赛时门控等组合式逻辑
├── i18n/           # 全站中/英双语词典与 Element Plus 语言同步
├── layouts/        # 前台主布局与路由过渡
├── lib/            # 工具函数与公共类型
├── router/         # 路由配置与顶部进度条
├── styles/         # Blueprint 明暗主题变量与全局样式
└── views/          # 前台页面视图
```

---

## 本地开发

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm dev          # 开发服务 http://127.0.0.1:5173（/api 自动代理到 127.0.0.1:8000）
pnpm typecheck    # vue-tsc 类型检查
pnpm test         # 单元测试
pnpm build        # 生产构建
```

在仓库根目录可直接运行：

```bash
make contracts        # 同步后端 OpenAPI 并重新生成 src/api/generated/schema.d.ts
make check-frontend   # 类型同步校验、ESLint、Prettier、测试与生产构建
```

---

## 设计要点

- **认证与安全**：前后台共用同源 `HttpOnly` Cookie 与独立 CSRF Cookie，密码与会话令牌不存入 `localStorage`。
- **工作台性能**：代码编辑器（Monaco + Shiki）与非首屏面板采用异步懒加载，首屏优先渲染题面并配骨架动画；支持按题目配置限制可选语言、本地草稿持久化与 `Ctrl+Enter` 快捷提交。
- **统一交互反馈**：操作型错误统一走顶部轻提示，字段校验错误紧贴输入框展示，未登录操作提供带回跳地址的登录引导。
- **双语支持**：顶栏支持 **中文 / EN** 实时切换并持久化至 `localStorage`。
