# `kf-coordinator`

KF-OnlineJudge 的 Rust 判题协调器，负责评测任务的状态机流转、Worker 租约分配、并发槽位准入、取消受理与超时恢复。

## 职责边界

- **独占评测状态写权限**：使用受限的 `kf_oj_coordinator` 数据库角色操作评测表，不访问账号或题库业务表，不执行数据库迁移。
- **内部 HTTP 接口**：
  - `GET /health/live`：进程存活探针。
  - `GET /health/ready`：数据库连接与最小权限就绪探针。
  - Worker 控制接口：租约领取（claim）、心跳续租、阶段推进、结果提交与停止确认。
  - 平台控制接口：取消评测、节点与队列状态查询、判题就绪检查。

## 启动

```bash
kf-coordinator --config /etc/kf-judge/coordinator.json
```

配置文件须为 `0600` 权限的普通文件，包含监听地址、数据库连接串、Worker 令牌列表、`platform_token`、并发准入配置与租约/恢复周期。
