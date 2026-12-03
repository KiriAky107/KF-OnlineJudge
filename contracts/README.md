# Contracts（跨服务契约）

集中存放 Python 平台、Rust 判题服务与 Vue 前端共用的版本化接口契约：

- `schemas/`：判题通知、清单、租约、阶段、结果与诊断批次的 JSON Schema。
- `openapi/`：平台 REST API 的 OpenAPI 快照（`platform.v1.json`）。

对应的合法/非法跨语言测试样例位于 [`tests/fixtures/contracts/`](../tests/fixtures/contracts/)，由 Python 与 Rust 共同校验。

## 更新与校验

修改后端 Pydantic 契约模型后，在仓库根目录执行：

```bash
make contracts   # 重新导出 JSON Schema、OpenAPI 与 frontend/src/api/generated/schema.d.ts
make check       # 校验快照同步及 Python/Rust 样例一致性
```

## 约束

- 跨服务传输采用有界 UTF-8 JSON（单帧上限 256 KiB），严格拒绝未知版本、未知字段、重复键与非标准整数。
- 敏感字段（令牌、编译诊断等）在调试输出中默认脱敏。
