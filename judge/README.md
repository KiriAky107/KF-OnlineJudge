# Judge（Rust 判题与沙箱工作区）

KF-OnlineJudge 的判题子系统由 5 个职责清晰的 Rust crate 组成（工具链固定为 **Rust 1.99.0**）：

| Crate | 职责 |
| --- | --- |
| `kf-contracts` | 跨服务通信契约、规范摘要与共享样例 |
| `kf-sandbox` | Linux Namespace、cgroup v2、seccomp、只读运行根、监督与清理 |
| `kf-engine` | 判题编排、输出比对与结果汇总 |
| `kf-worker` | 消费 AMQP 通知、拉取工件、调用沙箱工厂并上报结果 |
| `kf-coordinator` | 评测状态机、租约领取/续期、取消与超时恢复（见 [coordinator/README.md](crates/coordinator/README.md)） |

依赖方向严格保持：`worker -> engine / sandbox / contracts`，`coordinator -> contracts`，`engine -> contracts`，`sandbox -> contracts`。所有特权与系统调用均收敛在 `kf-sandbox` 内。

---

## 运行模型

1. **沙箱工厂（root）**：`kf-sandbox factory` 负责校验镜像权限、cgroup v2 预留与恢复日志，按需派生单次使用的独立 helper 进程。
2. **判题 Worker（普通用户）**：`kf-worker serve` 监听 RabbitMQ 通知，向 `kf-coordinator` 申请执行租约后拉取源码与测试数据，通过 Unix Socket 向工厂申请隔离执行，并把结果与清理证明回传给协调器。
3. **协调器（独立服务）**：`kf-coordinator` 使用受限 PostgreSQL 角色管理评测状态、租约、全局并发槽位与超时回收。

支持语言：**GNU C17 / C++20**、**CPython 3.13.16**（单文件 `main.py`）与 **OpenJDK 21**（默认包 `Main.java`），支持正式评测与在线自测。

---

## 常用命令

```bash
# 在仓库根目录执行
make check-judge      # cargo fmt、clippy 与单元测试
make coordinator      # 启动本地协调器 (127.0.0.1:8100)
make sandbox-probe    # 只读探测当前 Linux 内核与 cgroup 环境
```

核心 CLI 入口：

```bash
kf-sandbox check-runtime --config /etc/kf-judge/runtime.json
kf-sandbox factory       --config /etc/kf-judge/runtime.json
kf-coordinator           --config /etc/kf-judge/coordinator.json
kf-worker serve          --config /etc/kf-judge/worker.json
```

---

## 安全与隔离说明

- 沙箱要求 **Linux x86_64**、内核 >= 6.6 与完整的 **cgroup v2** 控制器；每次执行均强制校验隔离与资源上限，未通过校验直接拒绝执行。
- 每道测试点使用独立 tmpfs、UID/GID 与无外网 Network Namespace；期望输出保留在 Worker 侧比对，不挂载进用户运行根。
- 破坏性隔离与超限测试（`#[ignore]`）仅在无共享挂载、无外网、无业务凭据的独立 VM 中运行。
- 单机与多节点部署配置见 [deploy/README.md](../deploy/README.md) 与 [deploy/multi-node.md](../deploy/multi-node.md)。
