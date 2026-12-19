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
Redis 未启用或暂时不可用时，公开缓存走进程内存，后台任务沿用数据库互斥。
数据库模式下 API 的滑动窗口统一在 PostgreSQL 记账，Redis 断开或恢复时沿用同一预算。
升级前先执行 Alembic 迁移至 0122 或更新版本。每个 API 进程为独立限流事务预留最多 5 个额外数据库连接。
切换前的 Redis 计数不会导入新表，升级时应避开高峰并统一切换副本。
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

## 生产 Compose 部署

在有 Docker Engine、Compose v2、OpenSSL、jq 和 GNU 工具的 Linux 主机上，从仓库根目录执行。所用账号需要访问 Docker，并能创建站点数据目录。域名须解析到 HTTPS 入口。

```bash
sudo deploy/install-platform.sh --domain oj.example.com --caddy --admin site_admin
```

首次执行生成 `deploy/.env.prod`（0600）、配置独立数据库登录角色并运行
`alembic upgrade head`。指定 `--admin` 时，通过现有账号命令交互设置初始管理员密码。
重复执行沿用原密钥。会话使用每次登录独立生成的随机令牌。备份时单独保管
`.env.prod`，恢复已加密的模型、SMTP 和批量账号设置需要原 Fernet 密钥。

安装脚本更换 Web 镜像时会将上版的哈希静态文件保存在 `deploy/data/previous-assets/`。Nginx 仅在新版缺少对应的 `/assets/` 文件时读取上版，下一次换版时覆盖。自行部署静态站点时也应保留上一版资源，避免已打开的页面无法加载编辑器。

升级已有部署时重新运行安装脚本，以生成独立的 `KF_OUTBOX_DB_PASSWORD` 并授予发布和重判所需的权限。
离线部署的数据库连接配置也需单独提供 `database.outbox`，用户名为 `kf_outbox`。

学习 Worker 默认不挂载文件。启用代码审阅时，仅将已授权的源码副本按摘要命名，
放入独立目录（UID 10001，目录 0700，文件 0600），以只读方式挂载到学习容器。
将 `KF_OJ_LEARNING_REVIEW_SOURCE_ROOT` 指向该挂载点并设置 `KF_OJ_LEARNING_REVIEW_MCP_ENABLED=true`。
授权结束后移除相应副本。不得挂载题库、导入暂存区或完整制品库。

启用 Caddy 时开放 TCP 80/443 和 UDP 443。使用外部反代时，将公开站点指向
`127.0.0.1:18880`，沿用 [Caddy 模板](Caddyfile.prod.example) 的上传和 SSE 设置。
由可信反代覆盖 `X-KF-Client-IP`。Worker 使用各自的受信 HTTPS origin，
分别代理至 `127.0.0.1:18882`（平台内部 API）与 `127.0.0.1:18881`（协调器）。
按 [多节点说明](multi-node.md) 限制这两个入口的访问。注册节点直接从协调器领取任务，
可省略 AMQP 地址。

管理现有 Compose 实例时，从仓库根目录加载已生成的准入策略：

```bash
export KF_JUDGE_ADMISSION="$(cat deploy/data/prod-admission.json)"
docker compose --env-file deploy/.env.prod -f deploy/compose.prod.full.yml --profile caddy ps
```

默认准入支持旧版 GNU 题目。部署多语言运行时前，将与判题节点镜像配套的
`lock.json` 传给 `--runtime-lock`。沙箱和对应镜像完成独立环境验收后，
平台和节点均可显式传入 `--enable-spj`。ZIP 导入处理仍需按
[题库运维说明](admin-problems.md) 部署受信导题进程。

### 判题节点镜像与安装

将经独立环境验收的根拥有、只读运行时目录制成 SquashFS，
存放于忽略的 `deploy/data/judge-node/`。文件固定为
`legacy-gnu.squashfs`、`gnu.squashfs`、`python313.squashfs` 和 `java21.squashfs`。
`legacy-gnu` 须使用旧版 GNU 三字段 manifest，既有发布安装器生成该兼容目录。
其余三个目录保留原始 v2 `manifest.json`。制作制品时用
`mksquashfs <runtime-dir> <name>.squashfs -all-root -noappend`。

同目录的发布锁 `lock.json` 包含 `images` 对象，以这四个文件的无扩展名名称为键。
每项的 `sha256` 是发布方确认的 SquashFS 文件 SHA-256。
`gnu`、`python313` 与 `java21` 还须包含构建记录中的 `identity` 对象
（`toolchain_id`、`image_kind`、`image_revision`、`runtime_version` 和
`image_digest`）。`image_digest` 是原始 v2 manifest 的 SHA-256。

```bash
docker build -f deploy/Dockerfile.judge-node -t kf-judge-node:prod .
```

将获准的镜像（优先使用已验证的镜像摘要）分发到 x86-64-v3、systemd、cgroup v2 的判题主机。
该镜像用于分发文件，安装器提取文件并在宿主上挂载只读 SquashFS 和启动受限工厂。
主机需要 Docker、jq、SquashFS/loop 支持，并保留 UID/GID 1202 和 100000。
后台注册节点后，可在凭据窗口填写两处 HTTPS 地址并复制生产安装命令。
命令在终端中读取 Token，也可由自动化通过 `KF_NODE_TOKEN` 传入。

启用 SPJ 的节点使用已固定的 GNU 主镜像，只接收 v2 清单。需要处理旧版题目时，
另保留普通节点。确认后台显示节点在线且就绪后，使用 v2 合成 C++20 和 SPJ 提交进行独立环境验收。
已安装节点的镜像或配置需要变更时，先排空节点并确认执行清理完成。

### 备份与巡检

将 `deploy/ops/*.sh` 安装为 `/opt/kf/deploy/ops/` 下的可执行文件，
将同版 `healthcheck-kf.sql` 放在脚本旁，将三个 service 和三个 timer 安装到 `/etc/systemd/system/`。可在 root 私有的
`/etc/kf-ops.env` 中设置容器、数据库、目录、保留天数、巡检 URL 和 Webhook。
默认使用生产 Compose 的容器名、`/opt/kf/catalog-state` 与
`/var/backups/kf-onlinejudge`，每日 03:30 备份，每五分钟巡检一次。

```bash
sudo systemctl daemon-reload
sudo systemctl start kf-backup.service
sudo systemctl enable --now kf-backup.timer kf-healthcheck.timer kf-artifacts.timer
```

备份脚本用 `pg_restore` 完整读取自定义格式 dump，用 `tar` 检查题库归档，
排除导入暂存和可重建的工件锁文件。两项通过后原子发布目录，再清理超过
`KF_RETENTION_DAYS`（默认 7 天）的旧备份。磁盘需额外容纳一份新备份。
巡检服务通过 systemd 管理 `/var/lib/kf-healthcheck`，死信水位默认写入该目录的 `dead-letters`。
单独运行脚本时，可用 `KF_HEALTH_WATERMARK` 指定已有可写目录下的文件。
`dead_letters_in_window` 从上次成功查询前一分钟开始统计，首次回溯六分钟，重复告警可能来自重叠区间。
巡检根据完整目录中的 `.verified` 报告 `backup_age_seconds`，缺失或超过
`KF_BACKUP_MAX_AGE_SECONDS`（默认 36 小时）时告警。升级后先成功备份一次。
恢复演练在独立的临时数据库和目录中进行，用 `pg_restore` 检查表与行数，
用 `tar -tzf` 检查归档并核对工件，验收后清理临时库和文件。

同目录的 `dead-letters.queues` 保存上一次成功的数据库采样。查看 `router.queues` 可按优先级、当前比赛专属组和语言核对到期数量、最老等待秒数和最近 15 分钟的最后授权时间。未派发的到期重判单独计入 `router.rejudge_pending`，以最老到期批次的创建时间计算等待时长，以该批次的未派发数量跟踪进度。只更新重试时间不会解除告警。退避中、取消中和已取消的任务不计入积压。

默认等待阈值为 600 秒，可用 `KF_QUEUE_MAX_WAIT_SECONDS` 调整。按五分钟定时器连续两次采样（间隔 240 至 450 秒），同一队列都有空余容量、最早到期时间未推进、超过阈值且没有新授权时，`router.stalled=true`，巡检失败并走已有告警通道。全忙会中断连续判定。检查对应组的标签、语言、工具链、预算及重试配置，重判积压时另查 Outbox 派发进程。

### 工件容量与回收

在 `deploy/.env.prod` 设置 `KF_OJ_ARTIFACT_MAX_FILES`（默认 32768，上限 65536）
和 `KF_OJ_ARTIFACT_MAX_BYTES`（默认 8589934592，即 8 GiB，上限 16 GiB），
重新运行安装脚本生效。巡检通过 `KF_API_CONTAINER`（默认 `kf-oj-prod-api-1`）
内的 `kf-artifacts --usage` 读取文件数、字节数、实际配额和工件分区使用率。
任一达到 80% 时告警。写入和删除增量记账，目录变化或计数损坏时重新统计，
正常巡检或写入每小时核对一次。

`kf-artifacts.timer` 每小时分批检查超过 24 小时的工件，各批最多检查
100 个元数据和 100 个磁盘摘要，保留业务引用，清理孤立文件和过期暂存。
游标保存在备份目录，回收与备份互斥。源码、题目和自测输入共用配额，
仍有引用的历史提交不会自动过期。按两项配额各自的剩余量除以每日净增量，
取较短的可用天数安排扩容，同时预留导题和备份空间。
