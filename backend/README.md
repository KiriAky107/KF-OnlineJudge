# Backend（Python 平台服务）

KF-OnlineJudge 的平台后端基于 **Python 3.13.16**、**FastAPI** 与 **SQLAlchemy / Alembic** 构建，使用 `uv` 管理虚拟环境与锁文件（`backend/.venv`）。

平台 API、Outbox 发布器、题包导入 Worker 与学习助手 Worker 共享同一份代码包，以独立进程运行。

---

## 目录结构

```text
backend/
├── migrations/              # Alembic 数据库迁移（全仓唯一 Schema 管理入口）
├── src/kf_oj/
│   ├── api/                 # HTTP 路由、鉴权依赖、CSRF/体积限制与错误映射
│   ├── contracts/           # Pydantic 契约与 OpenAPI/JSON Schema 导出
│   ├── core/                # 配置与基础类型
│   ├── infra/               # 数据库、工件存储、协调器客户端与 AMQP 发布器
│   ├── modules/             # 业务域模块（跨域通过 public.py 协作）
│   ├── runtime/             # Agent 执行引擎与受控工具端口
│   └── workers/             # 题包导入、学习助手与诊断 Worker 入口
└── tests/                   # 单元与 PostgreSQL 集成测试
```

### 业务域模块

| 模块 | 说明 | 文档 |
| --- | --- | --- |
| `identity` | 账号、四级角色权限、会话、昵称、头像、SMTP 验证与批量建号 | [README](src/kf_oj/modules/identity/README.md) |
| `problems` | 不可变题目版本、题包导入、可见性与允许语言配置 | [README](src/kf_oj/modules/problems/README.md) |
| `submissions` | 幂等提交、在线自测、重评、排行榜与性能统计 | [README](src/kf_oj/modules/submissions/README.md) |
| `community` | 题目讨论、题解、楼内回复、点赞、站内公告与轮播图 | [README](src/kf_oj/modules/community/README.md) |
| `contests` | 比赛排期、赛题管理、赛时防作弊门控与积分结算 | — |
| `learning` | 训练计划、错因诊断、模型复盘与 AR-12 效果统计 | [README](src/kf_oj/modules/learning/README.md) |
| `skills` | 内置与社区声明式技能版本、草稿、审核与绑定 | [README](src/kf_oj/modules/skills/README.md) |
| `operations` | 运维统计与管理台概览查询 | [README](src/kf_oj/modules/operations/README.md) |

---

## 本地运行

先复制环境变量模板并填写本地数据库连接：

```bash
cp backend/.env.example backend/.env
```

在仓库根目录执行：

```bash
make install          # 同步 backend/.venv
make api              # 启动平台 API (127.0.0.1:8000)
make learning-worker  # 启动学习助手 Worker
make worker-check     # 检查所有后台入口配置
make check-backend    # 运行 Ruff、格式、契约与 pytest
```

独立运行 Outbox 发布器，将待评测事件推送至 RabbitMQ，并按批次调度重评任务。API 和发布器使用相同的 `KF_OJ_JUDGE_ADMISSION`。

```bash
cd backend
uv run --locked python -m kf_oj.workers.outbox
```

---

## 关键环境变量

| 变量 | 用途 |
| --- | --- |
| `KF_OJ_DATABASE_URL` | PostgreSQL 连接串（按进程使用最小权限角色） |
| `KF_OJ_AMQP_URL` | RabbitMQ 连接串（供 Outbox 发布器使用） |
| `KF_OJ_COORDINATOR_URL` / `KF_OJ_COORDINATOR_TOKEN` | 内部协调器地址与服务令牌 |
| `KF_OJ_BROWSER_ORIGINS` | 允许的同源浏览器 Origin 列表 |
| `KF_OJ_PUBLIC_REGISTRATION_ENABLED` | 是否开放公开注册（默认 `false`） |
| `KF_OJ_SMTP_ENCRYPTION_KEY` | SMTP 凭据加密密钥 |
| `KF_OJ_BATCH_PASSWORD_KEY` | 批量建号默认密码加密密钥 |

数据库迁移规则与最小权限角色说明见 [migrations/README.md](migrations/README.md)。
