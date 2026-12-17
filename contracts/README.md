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

## Worker 控制协议 v2

`control_version=2` 与清单代次独立。注册、心跳、路由拉取与对账、策略、指令、诊断和回执由 `judge_control.py` 和 `judge_control.rs` 定义。路由与诊断指令仅有契约，当前注册路径只提供影子观测。动作支持列表默认为空。安装和端点见[多节点部署](../deploy/multi-node.md#控制协议-v2-的影子节点)。

能力摘要取 `capabilities` 解码后补齐默认值的静态投影。版本、语言、动作、检查模式排序，v2 工具链按语言排序，准入模型沿用原有的空字段省略规则。对象键递归排序，紧凑 UTF-8 JSON 无尾换行，取小写 SHA-256。对照[规范字节](../tests/fixtures/contracts/canonical-worker-capabilities.v2.txt)和[注册回复](../tests/fixtures/contracts/judge-node-registered.valid.json)。标签、权重、会话和遥测不进入能力摘要。资源单位为字节和 millicores。单阶段内存恰好 536870912 B 符合默认上限，增加 1 B 即超限。此比较不能替代完整准入。
