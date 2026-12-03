# Tests（跨工程测试夹具）

本目录存放需要由多个子工程共同验证的共享测试材料：

- `fixtures/contracts/`：Python 与 Rust 共用的协议合法/非法样例。
- `fixtures/diagnostics-v1/`：诊断批次与边界量测协议样例。

各子工程的单元与集成测试保留在各自目录下（`backend/tests/`、`frontend/tests/`、`judge/crates/*/tests/`）。破坏性沙箱隔离测试仅在独立测试 VM 中手动执行。
