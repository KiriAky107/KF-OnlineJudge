# Deploy（本地依赖与部署说明）

存放本地开发基础设施配置（PostgreSQL 18 + RabbitMQ）以及单机、多节点和运维文档。

## 启动本地依赖

```bash
docker compose -f deploy/docker-compose.yml up -d
```

启动后在 `backend/` 中配置 `.env` 并执行数据库迁移：

```bash
cd backend
uv run --locked alembic upgrade head
```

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
