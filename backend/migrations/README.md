# Database Migrations（Alembic）

本目录是整个仓库**唯一**的 PostgreSQL Schema 与角色权限迁移入口，由后端 Alembic 统一管理。

## 常用命令

```bash
cd backend
uv run --locked alembic upgrade head    # 升级至最新版本
uv run --locked alembic current         # 查看当前版本
uv run --locked alembic history -r -5:  # 查看最近 5 条迁移
```

## 最小权限角色分工

数据库按进程职责划分独立角色，运行时各服务只使用对应受限账号：

| 角色 | 适用进程 | 权限范围 |
| --- | --- | --- |
| `kf_oj_platform` | 平台 API、Outbox 发布器 | 读写平台业务表，不直接写入判题执行终态 |
| `kf_oj_coordinator` | Rust `kf-coordinator` | 读写评测任务、租约与结果表，不访问账号凭据与题库管理表 |
| `kf_oj_learning` | `kf-learning-worker` | 读取学习投影与运行记录，不读取口令哈希与隐藏测试数据 |

新增业务模型须在 `migrations/env.py` 中显式注册元数据后再生成迁移脚本。
