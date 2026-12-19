# KF-OnlineJudge

一个由 **Rust 自研沙箱与判题引擎**、**Python/FastAPI 模块化平台** 与 **Vue 3 + TypeScript 前端** 构成的现代在线评测与编程学习平台。

---

## 核心特性

- **多语言安全判题**：基于 Linux Namespace、cgroup v2、seccomp 与独立 root helper 工厂的受控沙箱，支持 **C17 / C++20 / Python 3.13 / Java 21**，支持正式评测与在线自测。
- **可靠任务调度**：PostgreSQL 事务 Outbox + RabbitMQ + Rust 持久化协调器（`kf-coordinator`），支持租约续期、取消回收、单机多槽与多节点 TLS 判题。
- **完整 OJ 业务流**：题库与不可变版本管理、ZIP 题包导入、比赛与赛时防作弊门控（禁用语义补全 / Agent / 讨论）、OI 部分分与 CF 积分结算、提交重评、排行榜、首页轮播图与站内公告。
- **社区与学习助手**：题目讨论与题解（含 HOJ 风格楼内回复、点赞与题目工作台内嵌面板）、个人主页与笔记、规则驱动的训练推荐、可插拔技能目录与受控模型提示。
- **精细化后台与国际化**：四级角色权限（`super_admin` / `admin` / `problem_admin` / `user`）、统一用户管理（批量导入、范围生成、默认密码重置）、SMTP 注册邮箱验证，以及全站 **中文 / English** 切换。

---

## 仓库结构

```text
KF-OnlineJudge/
├── backend/       # Python 3.13 (uv) 模块化单体、FastAPI、Alembic 迁移与后台 Worker
├── judge/         # Rust workspace：契约、Linux 沙箱、判题引擎、Worker 与协调器
├── frontend/      # Vue 3 + TypeScript + Element Plus + Vite（前台与管理端）
├── contracts/     # 版本化 JSON Schema 与 OpenAPI 快照
├── deploy/        # 本地 Docker Compose 与单机/多节点部署说明
├── scripts/       # 架构边界检查、契约导出、镜像构建与发布脚本
├── tests/         # 跨语言共享协议样例
├── skills/        # 内置声明式学习技能
└── experiments/   # 性能与恢复实验脚本
```

### 架构边界

- **Python 平台**按业务域拆分为 `identity`、`problems`、`submissions`、`community`、`learning`、`skills`、`operations` 与 `contests`。跨域调用一律经过各模块的 `public.py`，`runtime` 通过注入端口访问业务能力。
- **Rust 判题栈**由 `kf-contracts`、`kf-sandbox`、`kf-engine`、`kf-worker`、`kf-coordinator` 组成。协调器独占评测状态写入权，判题 Worker 不直连评测数据库，所有用户代码均在受控沙箱内执行。
- 依赖方向与契约一致性由 `make architecture` 和 `make contracts` 自动校验。

---

## 快速开始

### 环境要求

| 组件 | 版本基线 |
| --- | --- |
| Python | `3.13.16` + `uv` |
| Rust | `1.99.0` |
| Node.js | `26.11.1` + `pnpm 11.28.4` |
| 数据库与队列 | PostgreSQL 18 + RabbitMQ（见 [deploy/README.md](deploy/README.md)） |

### 安装与工程检查

```bash
make install   # 安装 Python、Rust 与前端依赖
make check     # 架构边界、契约同步、Lint、测试、前端生产构建与 Compose 校验
```

Gitea 和 GitHub 的主干推送及面向主干的 PR 都运行只读工程检查。生产 Compose 使用占位值渲染，检查期间不启动生产服务。受信主干另运行 `make check-postgres`，在临时 PostgreSQL 18 中以生产角色迁移并核对授权，运行注册、路由和比赛验收。该任务只启动本地协调器，不执行提交源码。沙箱隔离仍需独立 VM 验收。

Gitea 需为 `kf-checks` 配置一次性低权限运行器，预装上表工具链、jq、Docker CLI 和 Compose 插件，不挂载 Docker 套接字，不注入部署凭据。仅允许受信主干任务使用 `kf-postgres` 运行器，需提供独立 Docker 环境、OpenSSL 和支持 cgroup v2 的 systemd 用户服务。仓库保护规则应要求工程检查通过，发布前另核对同一提交的 PostgreSQL 任务。

常用开发命令：

```bash
make format         # 格式化全部代码
make contracts      # 重新生成 JSON Schema、OpenAPI 与前端 TypeScript 类型
make worker-check   # 检查后台 Worker 配置
make sandbox-probe  # 只读探测当前 Linux 沙箱环境
```

### 启动本地服务

在不同终端中分别启动：

```bash
make api              # 平台 API       http://127.0.0.1:8000  (文档: /api/docs)
make frontend         # Vue 开发服务    http://127.0.0.1:5173
make coordinator      # 判题协调器      http://127.0.0.1:8100  (探针: /health/live)
make learning-worker  # 学习助手 Worker
```

---

## 子模块文档

- 后端平台与迁移：[backend/README.md](backend/README.md) · [backend/migrations/README.md](backend/migrations/README.md)
- 前端工程：[frontend/README.md](frontend/README.md)
- Rust 判题与沙箱：[judge/README.md](judge/README.md) · [judge/crates/coordinator/README.md](judge/crates/coordinator/README.md)
- 跨服务契约：[contracts/README.md](contracts/README.md)
- 部署与运维：[deploy/README.md](deploy/README.md) · [deploy/multi-node.md](deploy/multi-node.md) · [deploy/admin-problems.md](deploy/admin-problems.md)

---

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
