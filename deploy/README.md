# Deploy（本地依赖与部署说明）

存放本地开发基础设施配置（PostgreSQL 18 + RabbitMQ）以及单机、多节点和运维文档。

## 启动本地依赖

```bash
make infra-up
```

启动后在 `backend/` 中配置 `.env` 并执行数据库迁移：

```bash
cd backend
uv run --locked alembic upgrade head
```

## 可选 Redis 7

本地使用 `docker compose --env-file deploy/.env -f deploy/compose.dev.yml --profile redis up -d --wait`。
按 `deploy/.env` 中的 `REDIS_PASSWORD` 和 `REDIS_PORT` 设置 API 与 Outbox 的 `KF_OJ_REDIS_URL`。
本地模板默认 URL 为 `redis://:development-only-redis@127.0.0.1:6379/0`。

生产可用 `docker compose --env-file <受保护的环境文件> -f deploy/compose.prod.redis.yml --profile redis up -d --wait` 单独启动 Redis。
将随机密码写入环境文件的 `REDIS_PASSWORD`，例如用 `openssl rand -hex 32` 生成。
模板只发布回环端口。跨主机多副本使用同一个受限内网 Redis，统一配置 `KF_OJ_REDIS_URL` 和 `KF_OJ_REDIS_KEY_PREFIX`，并为不同站点选用不同前缀。
部署新 API 前先执行 `alembic upgrade head`。

API 的 `/healthz` 返回 `disabled`、`connected` 或 `degraded`，三种 Redis 状态下都保持 HTTP 200。
Redis 未启用或暂时不可用时，公开缓存和滑动窗口限流走进程内存，后台任务沿用数据库互斥。
数据库事务提交时更新对应缓存版本，旧键在 TTL 到期后回收。Redis 租约用于协调副本，数据库约束与锁负责业务一致性。

## 相关文档

- **离线单机交付**：[deploy/release/README.md](release/README.md)
- **多节点 TLS 判题配置**：[deploy/multi-node.md](multi-node.md)
- **题目维护与运维指南**：[deploy/admin-problems.md](admin-problems.md)

## 本地学习助手

启动独立学习助手 Worker（需使用仅具 `kf_oj_learning` 权限的数据库角色）：

```bash
make learning-worker
```

如需启用可选模型提示，在 `backend/.env` 中配置 OpenAI Responses 兼容端点与密钥即可；未配置时自动以规则引擎运行。
