# 多节点部署与 Worker 路由

当前版本先备份并通过 Backend Alembic 升级到 `0127_contest_results`，再部署同版 Backend、Outbox、单活动 Coordinator、管理端、factory、Worker 和巡检脚本。下文的早期迁移号仅标识功能首次引入的版本。默认 `compat`，升级不会自动切换派单模式。使用生产安装器时见[票据入网](#控制协议-v2-的影子节点)和[切换与回退](#动态领取与回退)。

## 比赛成绩升级核查

升级期间暂停发布、重评和结算，待旧进程退出、判题端可读取新版清单后再恢复发布。迁移不会改写历史评测和积分。上线前用只读查询列出正式提交错版、结算后发生重评的比赛，以及尚未声明部分分单位的题版。

```sql
SELECT s.contest_key, s.id AS submission_id, s.problem_version_id AS original_version,
       cp.version_id AS contest_version, e.problem_version_id AS current_version, r.settled_at
FROM submissions s
LEFT JOIN contest_editor_problems cp
  ON cp.contest_key = s.contest_key AND cp.version_id = s.problem_version_id
LEFT JOIN evaluations e ON e.submission_id = s.id AND e.is_current
LEFT JOIN rated_contests r ON r.key = s.contest_key
WHERE s.contest_key IS NOT NULL AND NOT s.upsolving
  AND (cp.version_id IS NULL OR e.problem_version_id IS DISTINCT FROM s.problem_version_id
       OR (e.rejudge_operation_id IS NOT NULL AND e.updated_at > r.settled_at));

SELECT p.slug, v.id, v.revision, v.judge_mode, cp.contest_key
FROM problem_versions v JOIN problems p ON p.id = v.problem_id
LEFT JOIN contest_editor_problems cp ON cp.version_id = v.id
WHERE v.published_at IS NOT NULL AND v.judge_mode IN ('spj', 'interactive')
  AND v.checker_score_unit IS NULL;
```

对第一份名单保留各次评测，逐场复核。未结算的正式提交可经审核后按比赛绑定版本重评，待任务完成并核对官方榜和滚榜终态后再结算。已结算比赛需另行审核积分纠偏，常规重评入口已关闭。

对第二份名单核对 Checker 或 Interactor 退出码 7 输出的 `points` 数值。旧版沿用大于 1 时除以 100 的规则。发布新版时确认 `checker_score_unit`，HOJ 题包在 `problem.checkerScoreUnit` 声明相同值。比例制 `ratio`（新题默认）取 0 到 1，百分制 `percent` 取 0 到 100。百分制的 1 只得该测试点的 1%。超出范围按判题错误处理。已绑定旧题版的比赛仍使用原规则，有歧义时暂停结算并复核。

## 固定双 Worker 拓扑

默认使用一个控制端和两个 Worker，每个 Worker 一个执行槽位；也可按下述方式显式启用有限多槽。至少一个 Worker 在独立机器/VM，保留现有 factory 隔离与停止确认。2026-11-16 已在同宿主的两个隔离 VM 上完成真实普通题与一次 Worker 进程故障接管；这不等同于跨物理主机性能基准或整套交付验收。

固定拓扑示例适用于独立 Worker 配置与手动搭建的环境。现有 immutable release 安装器仍生成单机 loopback 配置，尚未提供多节点配置生成/升级入口；不要直接修改受 release 绑定的已安装配置来套用本例。真实 VM 验证使用独立测试配置，不代表该安装器已支持多节点交付。

## 连接

- 控制端的平台、Coordinator、PostgreSQL 继续监听 loopback。
- 通过标准 TLS 反向代理分别提供平台内部 API 和 Coordinator 的独立 HTTPS origin。不要将内部服务路由混入面向浏览器的公共站点。
- Broker 提供 AMQPS listener。现有平台 outbox 可继续使用控制端本地 AMQP。
- Worker 使用 `https://control.example:8443/`、`https://control.example:8444/` 与 `amqps://USER:PASSWORD@control.example:5671/`。这些仅为占位，凭据只写入各节点 0600 配置。
- 私有 CA 可通过 Worker 的 `tls_ca_file` 指定绝对 PEM 文件路径；CA 同时用于 HTTP 与 AMQP。服务证书必须覆盖连接地址，不能关闭验证。未设置则使用各 TLS 库默认信任根。
- Worker 不接收数据库凭据，两个 Worker 的 ID/token、staging、factory、运行根和 UID 池各自独立。

最小配置变更（合入已有可运行配置，而不是丢弃 admission/runtime 设置）：

```json
{
  "coordinator_url": "https://control.example:8443/",
  "platform_url": "https://control.example:8444/",
  "amqp_url": "amqps://WORKER_USER:REPLACE_LOCALLY@control.example:5671/",
  "tls_ca_file": "/etc/kf-judge/control-ca.pem"
}
```

HTTP origin 不支持路径前缀。AMQP 使用既有 vhost 编码，根路径仍表示默认 `/`。

## 容量

默认：Coordinator 的 admission `max_concurrent_jobs` 为全局上限；每个 `workers[]` 的 `slots` 默认 1。Worker 的 admission `max_concurrent_jobs` 与 `prefetch` 均默认 1。多运行时 registry 内 legacy/multi_runtime 的容量仍需一致。

### M4 有限槽位与资源准入

显式启用两槽时，把同一节点的 Coordinator `workers[].slots`、Worker admission 的 `max_concurrent_jobs`/`prefetch` 均设为 2；全局上限单独设置。每槽独立执行完整作业，测试点仍顺序执行。共享 staging 的回收和 factory 全局停止证明只在所有本地槽空闲时执行。

当前每槽使用一个有界 AMQP 连接/consumer，HTTP 客户端在同节点槽之间复用。Broker 的同一用户 `max-connections` 配额至少应覆盖所有使用该用户的 Worker 槽数总和（两个节点各2槽至少4连接）；保留独立节点凭据时按各用户分别计算。还需核对 vhost 的总连接上限，计入 Worker 之外的 outbox 等连接；例如4个Worker槽加至多2个outbox连接需要vhost容量6。同步核对 channel/consumer 限制，启动后确认预期消费端都已建立，再接受性能数据。旧单槽部署的账号连接上限不能直接沿用，否则可能只剩一个节点消费。配置命令见 [RabbitMQ CLI 的用户和 vhost 限额](https://www.rabbitmq.com/docs/4.3/man/rabbitmqctl.8)。

Coordinator 节点配置片段（合入原有 id/token，非完整配置）：

```json
{
  "slots": 2,
  "task_cpu_millicores": 750,
  "resource_budget": {"cpu_millicores": 1500, "memory_bytes": 402653184}
}
```

- **S0**：省略 `resource_budget`，仅固定槽位准入。沙箱真实 cgroup 限制始终有效。
- 工件服务既有的并发读取限流保持不变；Worker 遇到429仅在原总2秒工件读取预算内短暂等待，404/鉴权拒绝不会重试，预算耗尽仍按基础设施错误处理。
- **S1**：设置预算。领取事务中每个未证明清理完成的 attempt 预留固定 CPU 配额和 `max(compile_limits.memory_bytes, run_limits.memory_bytes)`。编译、运行和阶段切换使用同一整作业预留；不按实际峰值预测，不提前释放。临时不足返回 capacity，任务保持 queued，不消耗 attempt，后续既有通知重试。
- `task_cpu_millicores` 默认 1000，必须与该节点 native runtime 的 `1000 * task_cpu_quota_us / cpu_period_us` 一致（非整数向上取整）。这是 CPU 带宽容量，不是 CPU 时间限额或利用率；任务间相同，因此 CPU 维度近似静态槽上限，内存才随声明限额变化。
- 上述384MiB例子只适用于所有已广告单作业内存 ceiling 不超过该值的节点。保留 Java 等更高启动内存需求时应提高预算，不能为套用示例而降低运行时最低限制。
- 预算是扣除控制服务和 supervisor 预留后可供作业使用的容量。Coordinator 启动拒绝不能装入 admission 中任何单作业内存 ceiling 的节点预算；CPU 也必须至少装入一份任务配额，避免合法任务因配置永久排队。
- 同时配置 native factory 的 `max_concurrent_runs`、UID 池以及 aggregate CPU/内存/进程/工作目录预算。它原有的“槽数 × 单任务 ceiling + supervisor”硬校验不放宽；不要仅改 Worker 槽数。managed prepare 保留固定宿主布局与父 cgroup 限制，旧 immutable 安装器仍不负责生成这些多槽配置。

更改槽数或 native quota/预算前先排空相关 Worker 并确认旧 attempt 清理完成，再一致更新 Coordinator、Worker 和 factory 配置。

预算配置是可信运维声明，不自动探测宿主资源，不跨机器迁移已领取任务，也不更改租约、fencing 或清理证明语义。

## 最小验证

1. 启动控制端和两个 Worker，提交同一组真实普通题作业，记录每次 attempt 的 Worker ID 与时间，确认两个节点都完成且时间重叠。
2. 在一个 Worker 正在判题时停止该进程；由 factory 完成旧执行清理。必要时重启原 Worker 完成停止报告，再由另一 Worker 接管。不能把租约过期直接当成旧任务已停止。
3. 同一小批提交分别用一个和两个 Worker 运行，记录完成时间、吞吐量、排队时间及资源条件。无需假定线性提速。

复用现有隔离环境。此处不要求重做旧安装、冷恢复或全故障矩阵；真实运行结果单独记录，不以配置检查或单元测试代替。

## 多槽阶段验证状态（2026-11-17）

默认仍为单槽。多槽和资源预算为显式启用能力，本阶段尚未完成稳定性能验收，不建议把下列数据解释为生产就绪或调度提速。

- 定向检查：Coordinator 12项通过；相关check-judge为182通过、49项既有VM专用检查忽略，fmt/clippy及架构检查通过。此后工件429反压改动的Worker 19项和clippy通过。
- 真实双VM各2槽。固定槽位S0观察到两节点各512MiB整作业预留；预算S1观察到384/256MiB，两个节点都记录Memory拒绝，等待任务最终完成。CPU采用每作业750m固定quota，S1节点预算1500m/384MiB。
- 最后一次预热后的S0首批8/8首次AC，11.333秒；S1首批最终8/8 AC，但一项编译阶段lease_lost，清理后由另一节点第二attempt完成。该批38.321秒含重试，性能样本无效；预定S0→S1→S1→S0未完成，不能计算有效性能比。
- 运行在同宿主嵌套VM，A含控制服务且2vCPU，B为1vCPU；不是独立物理机扩展测试。55次宿主OOM事件采样未见OOM，但尚未定位租约丢失原因，不能据此排除控制面延迟等问题。
- 先前调试轮存在配置/启动/连接就绪问题及一次artifact_unavailable；其HTTP状态未记录，429适配修复不构成该次失败根因已证实。

当前保留实现与真实功能证据，后续应先定向定位多槽负载下的lease_lost，再决定稳定性验收和合并。不要通过放宽超时或反复完整重跑掩盖失败。原始结果、完整JSON校验记录和资源清理记录保留在本地阶段报告中，不上传凭据、题目工件或VM磁盘。

补充原始预热证据：warm_a有两项初次attempt报告cleanup_failed且报告内cleanup_complete=false，随后停止证明完成清理，数据库最终cleanup_complete=true并重试AC。预热未计入性能，但必须保留该异常；最终清理完成不等于首次执行无异常。

### 控制面失败分类与升级顺序

Worker 保持原有安全取消、请求超时和重试次数，不再把所有取消统称为租约丢失：

- `lease_lost`：控制请求返回409（租约/身份/fencing/撤销或状态拒绝），或本地保存的有效租期确实耗尽。409不等于已确认超时。
- `control_plane_unavailable`：请求超时/传输失败、其他HTTP拒绝、续租响应读取/解析失败或期限无效。无效期限包含小于原500ms安全余量或超过原300000ms范围，不能把这些情况当成已到期。
- `worker_shutdown`：Worker服务停止触发取消，不等于用户取消评测。

并发续租和阶段上报共享首个取消原因，后到的停机/拒绝不覆盖它。清理失败仍保持原来的失败优先级，不被诊断标签掩盖。日志仅记录操作、Worker/evaluation/attempt标识、stage序号、状态分类，以及续租耗时和剩余租期；不记录token、URL或响应正文。

两个新增值同时用于v1/v2结果枚举。新读取端仍可读取旧结果，但旧的严格读取端会拒绝新值，因此不能先单独升级Worker。部署顺序：排空并停止旧Worker → 升级Backend与Coordinator的同版契约/结果读取能力（以及显示枚举的前端）→ 验证控制端启动 → 启动新版Worker。无需数据库迁移；回滚旧读取端前须确认不会再收到或读取包含新值的结果，不能仅回滚二进制并假定兼容。

## 后台注册节点

以下为 `0110_judge_nodes_cluster` 引入的 v1 兼容流程。在后台「判题节点」注册节点。记录一次性显示的 Token，合入 Worker 的 0600 配置。启用注册模式时使用以下字段，并保留原有 `coordinator_url`、`platform_url`、`admission`、`socket`、`staging` 与 TLS 设置。

```json
{
  "node_id": "11111111-1111-4111-8111-111111111111",
  "node_token": "REPLACE_WITH_ISSUED_TOKEN",
  "max_concurrency": 2,
  "heartbeat_url": "https://control.example:8444/",
  "node_tags": ["default"]
}
```

`node_id` 替换原 `worker_id`，`node_token` 替换 `service_token`。省略 `heartbeat_url` 时使用平台 origin。节点槽位取注册上限与 Worker 上限的较小值，仍受全局 Coordinator 准入和本机 factory 约束。通过平台的受信 TLS origin 上报心跳和读取制品，通过 Coordinator 的受信 TLS origin 领取、续租和上报。Worker 依旧只读取经有效租约与节点身份共同授权的制品。Worker 对校验后的制品使用进程内 64 MiB、256 项 LRU。

注册节点从 Coordinator 领取兼容的持久化队列记录。Outbox 继续投递 RabbitMQ 通知，供以原静态配置运行的 Worker 使用。两种模式共用同一个领取事务，可并存。纯注册部署可以省略 Coordinator 的 `workers` 和 Worker 的 `amqp_url`。

Worker 每 5 秒上报心跳。已启用 Redis 时，平台写入 15 秒 TTL 的节点心跳键。PostgreSQL 保存节点和任务权威状态，Redis 故障时心跳与任务继续工作。注册节点每 10 秒尝试续租，续租期限至少 30 秒。Coordinator 在节点心跳超时且租约到期后作废旧领取，同一评测最多重派两次。原节点恢复时仍要取得本地停止与清理证明，才能释放该节点原占用的槽位。

后台排空立即关闭领取。轮换会吊销正在使用的 Token，应先排空并等待在途数归零。Worker 可以用 `SIGUSR1` 停止领取，用 `SIGUSR2` 恢复本地领取许可。后台设置的排空或禁用继续由管理员解除。启用注册模式的 Worker 收到 `SIGTERM` 后先等待在途评测收尾。后台删除要求节点离线、无在途评测，且该 worker 的所有历史 attempt 均已证明清理完成。遇到 409 和 `pending_cleanup` 计数时，保留原身份并恢复原工厂补交停止证明。兼容节点变更的响应头 `X-Request-ID` 可用于查询节点审计中的操作者和变更前后状态。更换节点 ID 时使用独立 staging 和对应的 factory。

## 控制协议 v2 的影子节点

从 `0123_worker_registration` 引入票据和会话。以下命令默认只观测新节点，**不会启动领取循环或增加生产并发**。每个身份独占一套 factory、staging 和 UID 池。票据安装前清除继承的 `KF_NODE_ID`、`KF_NODE_TOKEN`、`KF_AMQP_URL`。如需远程诊断，在生成模板和安装两步同时追加 `--diagnostics read` 或 `--diagnostics maintenance`，默认关闭。

1. 使用目标发布包的原始 `images/lock.json` 离线生成签发请求。安装时使用同一版本的部署脚本、jq、标签和 SPJ 选项，避免配置字节变化导致摘要不符。

   ```bash
   bash deploy/install-judge-node.sh --template-lock /path/to/images/lock.json \
     --region east --node-tags default
   ```

2. 管理员审核模板后，在受信平台通道携带管理员会话和 CSRF 保护，将该 JSON 提交到 `POST /api/v1/admin/judge-node-enrollments`。票据默认且最长有效 600 秒。将响应中的 `ticket` 单独注入新机器的 0600 私有文件，避免写入命令行和日志。未消费时可用 `DELETE /api/v1/admin/judge-node-enrollments/{enrollment_id}` 撤销。
3. 在新机器上执行以下命令。示例沿用安装器的单槽限制。

   ```bash
   sudo bash deploy/install-judge-node.sh --image "$KF_JUDGE_IMAGE" \
     --enrollment-file /run/secrets/kf-enrollment --region east --node-tags default \
     --platform-url https://control.example:8444/ \
     --coordinator-url https://control.example:8443/
   ```

4. 安装器把票据复制至 `/var/lib/kf-judge/identity/ticket`。部署系统应及时移除原注入文件。Worker 在该独立目录内以 0600 原子保存 `identity.json`，注册成功后删除工作票据。保留身份目录用于重启恢复，禁止复制给第二台机器。当前实例心跳失效前，其他实例无法接管。
5. 在管理端查看影子容量，或读取 `GET /api/v1/admin/judge-nodes/v2` 和 `GET /api/v1/admin/judge-nodes/{node_id}/snapshot`。心跳周期 5 秒，15 秒过期。等待首份策略确认、未绑定模板或有未清理预留时均不计容。预建身份只有显式通过 resume 切换后才使用新心跳，缺少授权模板时只显示遥测。切换前先排空旧进程。观测就绪不证明隔离通过。

### 动态节点预算与重试

签发模板、注册和心跳均核对单作业预算。扣除 supervisor 后，内存须覆盖所有已声明语言的编译与运行上限。例如上限 512 MiB 时，384 MiB 会被拒绝，512 MiB 可用。交互模式还要求至少两个 helper 和两份单任务 CPU 配额。比赛专属组按已发布题版逐语言核对完整清单，包括选手与 checker 的工具链、各阶段限额、包大小和总时限。交互运行内存按两者之和计算，编译阶段取峰值。空载时也无法覆盖全部赛题会返回 409 和 `contest_judge_group_unavailable`。临时占满槽位不影响该预检。

平台和 Coordinator 使用同一份 `KF_JUDGE_ADMISSION`。总尝试次数取评测上限、全局 `max_retries + 1` 和 4 的最小值。节点必须覆盖全局允许的重试范围，默认至少两次重试。提高全局上限前先排空并核对存量模板、节点策略和待确认注册。先发布平台和 Coordinator，再更新 Worker。若新注册因重试不足收到绑定当前请求的 412，按 `required_retries` 修正策略并重启。拒绝不消费票据或推进会话代次。若旧模板不允许提高上限，需重新签发匹配的模板。

### 注册恢复与续期

先升级平台、Coordinator 和内网代理，再配套发布 Worker、`Type=notify` 单元和续期脚本。安装和续期等待本次进程收到心跳回执，v2 还要求就绪采样已确认当前策略。影子节点只需完成观测，无需领取作业。若工厂刚被探测，能力采样遇到明确的 Busy 最多退避两次。启动超时应检查服务日志、节点快照和清理占用。

注册日志包含上次确认的代次和待确认的完整请求。必须保留该文件和原密钥。只有匹配已提交请求的长期凭据可取得 410 过期回执，普通 409 不推进代次。心跳暂时失败时暂停新领取，在原有效期内重发相同样本。首次续租后若读取清单或准入失败，Worker 通过 `router/abandon` 撤销未启动的授权，仍须通过 `stopped` 完成清理。

### Worker 内网代理白名单

在两处受信 HTTPS 入口按方法和路径放行，其余默认拒绝。下表使用生产 Compose 的回环上游。花括号代表单个路径参数。保留 `Authorization`、`X-Judge-Node-ID`、`X-Judge-Instance-ID`、`X-Judge-Session-Epoch`、`X-Worker-ID`、`X-Fencing-Version`、`X-Node-Token`、`X-Lease-Token` 和 `X-Judge-Consumer-Ready`，禁止记录认证头和请求正文。

| 上游 | 方法 | 允许的路径 |
|---|---|---|
| 平台 `127.0.0.1:18882` | POST | `/api/v1/internal/judge-nodes/register` 和 `/api/v1/internal/judge-nodes/{node_id}/` 下的 `heartbeat-v2`、`control/poll`、`control/receipts` |
| 平台 | GET | `/api/v1/internal/evaluations/{evaluation_id}/attempts/{attempt_id}/` 下的 `manifest`、`artifacts/{digest}` |
| Coordinator `127.0.0.1:18881` | POST | `/internal/` 下的 `router/pull`、`router/reconcile`、`router/abandon`、`renew`、`stage`、`progress`、`report`、`stopped`、`diagnostics/start`、`diagnostics/finish` |
| Coordinator | GET | `/internal/pending-stops`、`/internal/diagnostics/pending` |

兼容消费者按需另放行平台 `POST /api/v1/internal/judge-nodes/{node_id}/heartbeat` 和 Coordinator `POST /internal/claim`、`POST /internal/claim-next`。动态切换后关闭旧领取路径，保留在途收尾。Worker 入口禁止访问 `/internal/operations/*`、`/internal/cancel`、管理 API 和数据库。

## 动态领取与回退

`0124_dynamic_router` 引入集群模式。默认 `compat` 保留原领取入口和静态总闸。`shadow` 也只通过旧入口发放。两种模式都可以在管理端查看 v2 容量估算。核对静态与托管 Worker ID 无交集，同一工厂、staging 和 UID 池只能登记一次。

1. 审核资源模板并按上节签发票据。准备参与动态调度的节点在安装时增加 `--dynamic-pull`。已有影子节点在停机后可将私有配置中的 `shadow_registration.pull_enabled` 设为 `true`，保留原身份目录。未显式启用的节点仍只观测。安装器的 maintained factory 继续限单槽。
2. 暂停新提交和新诊断，排空旧队列，停止旧消费者的认领。按第 5 步核实作业预留和独占诊断均归零。在仓库根目录以运维身份连接目标库，用第 5 步查到的模式和版本替换示例值，执行 `psql -X -v source=compat -v target=dynamic -v expected_revision=1 -f deploy/ops/switch-judge-router.sql`。核对输出模式、策略和新版本。切换与授权共用事务锁，存在未清理作业预留时切换会失败。等待对应 Worker 按原绑定完成清理，不得手改清理标记。
3. 动态模式只开放带会话头的 `/internal/router/pull` 和 `/internal/router/reconcile` 用于领取及对账。旧控制链路保留收尾能力。内网代理须转发 `X-Judge-Session-Epoch` 至两个服务。检查管理端模式、就绪槽位、策略回执和平台认证的 `HEAD /internal/operations/judges`，收到 204 后恢复提交。新增合格节点不需要重启 Coordinator。全忙时仍可就绪，全部排空或过期时返回 503。
4. 管理端的节点策略要求当前会话代次、策略版本和原因。路由标签须在入网模板内。空语言列表表示节点已核验的全部语言。维护、禁用和排空均停止新授权，缩容保留已有租约。策略更新后等 Worker 确认再接单。管理接口提交的 `draining` 对应 v2 策略快照的 `drain`。未清理数包含失联和被接管的旧任务，不能按心跳忙碌数判断排空。
5. 若仅需停用评分或集中等待，在管理端切到 `fair` 或 `immediate` 即可。完整回退时暂停提交和新诊断，待队列消化后在后台排空动态节点，保留心跳、对账与停止通道。双向切换前执行下列只读核对，最后两项都应为零。数据库切换触发器检查作业预留，独占诊断需另行核实。

   ```sql
   SELECT mode, strategy, revision FROM judge_router WHERE singleton;
   SELECT count(*) AS uncleared FROM judge_attempts WHERE cleanup_complete IS DISTINCT FROM true;
   SELECT count(*) AS diagnostics FROM judge_node_commands
     WHERE started_at IS NOT NULL AND stopped_at IS NULL;
   ```

6. 核对旧身份、容量和专属组限制，确认旧入口不会绕过维护或亲和性限制。用第 5 步查到的版本替换示例值，执行 `psql -X -v source=dynamic -v target=compat -v expected_revision=2 -f deploy/ops/switch-judge-router.sql`，确认返回 `compat`。恢复兼容代理路径与消费者，确认就绪和巡检通过后恢复提交。保留会话、预留历史和审计数据，无需降级数据库。

正反向切换都使用上述脚本。脚本先取得与策略更新相同的事务锁，再按来源模式和版本更新单例，保留数据库触发器校验。若锁超时、版本不匹配、诊断仍在执行或提交结果不明，先重新执行第 5 步，核对状态后再决定是否重试。

### 巡检与排障

按[备份与巡检说明](README.md#备份与巡检)安装同版 `deploy/ops/healthcheck-kf.sh` 和 `healthcheck-kf.sql`。执行 `sudo systemctl start kf-healthcheck.service`，用 `sudo journalctl -u kf-healthcheck.service -n 10` 查看 JSON。要求退出码 0、`status=ok`、`submissions_ready=true`，并核对 `router.mode`、`router.strategy` 与管理端一致。

- `compat` 和 `shadow` 的 `online_judge_nodes` 沿用最近 15 秒在线的 v1 注册节点数，纯静态 AMQP 环境不满足此项。此时 `router.v2_ready_slots`、`router.v2_free_slots` 仅为估算。
- `dynamic` 仅计入 `judge_router_capacity.ready_slots > 0` 的节点。就绪槽位大于零而空闲为零表示可能全忙。没有就绪节点时巡检失败，查管理端 `blocked_by`、心跳时间、策略版本、`pull_enabled`、熔断和未清理预留。核对 `router.active_diagnostics` 与节点独占诊断占用。巡检不触发诊断或清理。

### 集中匹配与熔断

`0125_router_health` 引入四种集群调度策略，只有在 `dynamic` 下参与发放。动态 Worker 的每个空闲槽最多等待 500 ms，控制请求预算只有 1 秒时立即匹配。未提交的等待随连接断开或进程退出失效，结果不明时按原请求 ID 对账。旧 Worker 的零等待请求仍可用。

管理端「动态容量」中的调度策略对下一次授权生效，无需排空已有租约。先用默认的 `observe`，在有多个可行节点时查看 Coordinator 的 `kf_coordinator::router=info` 日志。日志同时给出得分排序、建议节点和轮转节点。显式设置 `RUST_LOG` 时需包含该目标。

| 策略 | 等待与分配 |
|---|---|
| `observe` | 集中匹配，记录排序，按最久未获授轮转 |
| `score` | 在同一任务的可行节点之间按分选择 |
| `fair` | 关闭评分，保留集中匹配和轮转 |
| `immediate` | 关闭评分和集中等待，保留动态容量与安全门禁 |

节点权重限于注册模板的 `min_weight` 到 `max_weight`，两项默认均为 100。调权后等待策略确认。健康分反映近期租约异常、连续基础设施故障和恢复折扣。任务打分还使用空闲比例、同类任务耗时、控制往返耗时和重试避让。调度采样与选手成绩隔离。组队列显示当前到期任务数和最长等待秒数。

连续三次节点基础设施故障或五分钟内两次可归因的租约失效会停止新授权 30 秒。熔断期间可在管理端填写原因并确认「复位熔断」。仅 Backend 使用平台凭据调用 Coordinator 的复位接口，禁止向 Worker 代理开放该接口。复位和冷却到期都只进入半开，心跳、清理及策略须仍有效。唯一一次真实试单正常终结后以半权恢复，连续三次正常终结恢复全权。试单失败使冷却时间翻倍，最长五分钟。复位不会清除旧预留。

### 阶段 4 的远程诊断和清理

先迁移至 `0126_node_commands`，再发布 Backend、Coordinator、管理端、factory 和 Worker。安装器在离线生成模板和使用票据安装时都接受 `--diagnostics`，默认 `off`。选择 `read` 只声明 `config_summary` 和 `factory_health`。逐台确认维护条件后，选择 `maintenance` 还可声明 `runtime_mount` 和 `sandbox_smoke`。授权上限来自票据模板，实际动作取 Worker 的 `shadow_registration.supported_actions`。可在模板批准范围内减少动作或设为空数组，排空并重启 Worker 后按新代次生效。没有协商的动作不下发。无须开放 Worker 入站端口。

- 只经受信 HTTPS 出站访问平台的 `heartbeat-v2`、同节点下的 `control/poll` 和 `control/receipts`。保留 Bearer 和 `X-Judge-Instance-ID`，代理读超时应大于 4 秒的等待上限。轮询不续心跳。对 Coordinator 仅增加 `POST /internal/diagnostics/start`、`GET /internal/diagnostics/pending` 和 `POST /internal/diagnostics/finish`，保留节点身份与会话头。禁止向 Worker 暴露平台操作接口。
- 在节点列表打开「远程诊断」，填写无敏感信息的原因。配置读取用当前配置重算能力摘要，一致时展示注册值和模板。factory 健康响应不授予执行权。挂载校验和固定样例要求维护策略已应用、无任务或遗留预留，且具备对应语言的 v2 镜像身份。挂载检查由本机 root factory 复核已注册镜像和只读属性。冒烟编译和运行仍分别通过沙箱隔离门禁，结果不进入评测或评分。自检后须单独恢复上线。
- 管理员权限在受理事务内复核。撤权阻止后续写入和重放，已受理指令按原有效期和绑定继续处理。浏览器在当前标签页中暂存原请求 5 分钟，结果不明时先按 ID 查询，仅在查无记录或清理尚未转发时按原请求重试。保留身份目录中的 `control.json` 用于去重。新会话即使关闭诊断或日志丢失，也会从 Coordinator 查询待清理命令，只补交停止证明。独占探针必须清空 staging，并通过原配置绑定的 factory 停止检查。证明缺失时即使换代或切回在线也不会恢复容量。回退时先停发，保留心跳、回执和清理接口直至占用归零。
- 强制清理前先停止派单，核对原评测、attempt、代次、fence 与到期时间，再二次确认。续租或目标变化时刷新重查。Coordinator 只撤销该绑定并沿用停止对账流程。管理员确认不构成停止证明，未清理的原预留继续保留。
