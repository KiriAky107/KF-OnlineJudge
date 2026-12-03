# 跨服务契约

`schemas/` 保存版本化 JSON Schema，`openapi/` 保存平台 API 快照。
共享合法/非法样例位于 `tests/fixtures/contracts/`，Python 与 Rust 必须共同验证。

目前只固定最小判题通知：`schema_version=1`、`kind=judge.evaluation`、UUID 格式的
`evaluation_id`。它不包含源码、隐藏数据、租约或执行授权；消费者仍须向协调器领取。
未知版本、未知类型及未知字段均拒绝。

`make contracts` 从 Python 模型生成 Schema/OpenAPI，并生成前端 API 类型。
`make check` 检查快照未过期及两种语言对样例的接受/拒绝一致。
执行器私有规格与 FD 协议属于 Sandbox；平台不接收 argv、宿主路径或执行镜像路径。

普通题提交协议现有 `judge-manifest`、`judge-lease`、`judge-stage`、`judge-result`
和本地可信 `judge-admission` v1 模型。清单绑定源码、不可变题目版本、按序工件摘要、
C17/C++20、固定 GNU 工具链版本及编译/运行预算；租约绑定 evaluation/attempt/Worker
与 fencing 版本。Root 权限、执行和 DB 状态转换接口仍由各自服务实现，解析清单或租约
不授予执行权。

Python/Rust `decode_wire` 在解析前限制 256 KiB UTF-8 JSON，拒绝重复字段与非法数据，
传输边界错误不回显输入。令牌及编译诊断的默认调试输出隐藏内容。`serde_json` 的运行期
直接依赖用于此有界解码，不引入 IO、网络或数据库。

Schema 描述结构；模型另外核对规范 UUID、严格整数（拒绝 `1.0`/布尔值）、工件总大小、
重复测试点、预算相容、诊断 UTF-8 字节数、编译状态/产物、清理失败和实际结果汇总。
JSON Schema 的 integer 按数值判断，允许 `1.0`；不能替代协议解码。共享样例中的
`invalid-semantic-*` 结构合法但被两种语言模型拒绝，其他非法样例同时验证结构拒绝。
样例全为合成元数据；其中令牌、摘要不是已签发凭证或实际隐藏测试数据。

Coordinator 必须在事务锁内核对当前租约及状态规则，并将结果和授权清单比较：
完整用例次序、数量和清单摘要不能只靠报告自身校验。已提交报告的幂等确认与过期租约
拒绝分别处理，旧 attempt 无权改写结果。`cancelling` 在实际停止确认前不得转为
`cancelled`；清理失败必须保留独立故障，缺失计量始终为 null。

生成器 `export.py` 是开发工具，允许读取 API 组合层；运行期的契约模型禁止依赖业务模块。
# 任务清单字节身份

Python/Rust 的 `manifest_bytes` 输出同一 UTF-8 JSON：递归排序对象键，无额外空白/换行。
清单摘要是这些确切字节的 SHA-256，不能使用数据库 JSONB 的输出顺序或任意 prettify 后的字节。
共享 `canonical-manifest.v1.txt` 为合成示例的字节验收，平台内部响应复用这些序列化字节。

## 离线恢复字节复制协议

`restore-io-request/reply` v1 用于 Python 恢复操作器与 Sandbox 的 `kf-restore-io`。
共享 46 项合法/非法元数据样例在 `tests/fixtures/restore-io/examples.json`。
请求仅含固定域内规范文件名、既有 OS 身份/模式、字节数和摘要；不接受源/目标宿主路径、
命令或服务操作。每行请求最多 256 KiB、回复 64 KiB；重复/未知字段、严格整数违规及
总量/批次/状态不一致均拒绝。单批至多 256 文件、64 MiB，较大单文件独占批次且不超过
256 MiB；整个已验证清单至多 131072 文件、12 GiB。接收端仍独立核对固定 Root 单元、
真实限额、只读备份卷与停止的写入者。新上限要求配套的 Python 操作器和 Rust 复制器；
旧版本继续拒绝超过自身上限的清单。样例覆盖旧边界以上、新边界及超界请求和回复。`execution_verified` 始终为 false；复制回复
不能证明业务恢复、正常就绪、判题或恢复时间目标。Schema 描述结构，跨字段规则需模型校验。

## 判题运行观测

`judge-status.v1` 是协调器提供给平台管理员的只读快照。三个队列计数和节点占用达到 128 后保留截断标记。最近的重试按第 2 次及以后的实际领取时间排列，只有前一次已确认清理的系统故障提供错误类别。`consumer_ready` 表示最近 5 秒内有已认证的空闲 Worker 在订阅队列后完成了无待清理项的轮询，并带有有效的工厂健康观测（各执行槽共用，最多复用 30 秒）。启动前的轮询不报告就绪。旧协调器缺少该字段时平台按未就绪处理。平台使用同一观测路径的受权 HEAD 读取就绪位。仅 HTTP 204 允许新请求进入，旧版的 HTTP 200、超时等均按未就绪处理。该读取不查询队列统计或重试明细。每次执行仍独立核验隔离。示例 `tests/fixtures/contracts/judge-status.valid.json` 使用合成的节点标识、时间和计数，其中一次重试来自已移出配置的旧节点。
