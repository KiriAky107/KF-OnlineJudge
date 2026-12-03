# Single-Node Offline Delivery

本目录定义 KF-OnlineJudge 单机离线交付规范（`contract.v1.json`），将平台应用、四语言判题运行时与安装运维脚本打包为可离线部署的发布包。

详细结项与验收范围记录见 [PRERELEASE-CLOSEOUT.md](PRERELEASE-CLOSEOUT.md)。

## 节点基线要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Arch / CachyOS，Linux `x86_64-v3`，glibc 2.44，systemd 262，cgroup v2 |
| 内存 | 至少 4 GiB |
| 磁盘 | 至少 12 GiB 可用空间（由 preflight 脚本按实际包体与预留空间校验） |
| 依赖服务 | PostgreSQL 18 与 RabbitMQ（离线介质准备） |

构建与安装命令见 [`scripts/release/README.md`](../../scripts/release/README.md)。
