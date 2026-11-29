# 可复现实验

每次实验保存 Git 提交、环境、配置、负载摘要、原始事件、结果和复现命令。先明确正确性检查和验收指标。

`results/` 默认忽略。只提交去标识摘要和原始材料的复现索引。

## 复算单、双 Worker 对照和故障接管

本地实验归档保留了预热后的四批单、双 Worker 对照和一次 Worker 进程中途退出后的接管。用后端的 Python 3.13 环境复算聚合指标：

```sh
mkdir -p experiments/results
backend/.venv/bin/python experiments/summarize_worker_trial.py parallel \
  /path/to/multinode-fair-20261117/accepted-result.json \
  > experiments/results/parallel-summary.json
backend/.venv/bin/python experiments/summarize_worker_trial.py worker-recovery \
  /path/to/multi-node-20261116/accepted-result.json \
  > experiments/results/worker-recovery-summary.json
backend/.venv/bin/python experiments/summarize_worker_trial.py stage-trace \
  /path/to/m4-control-smoke-20261117/a-result.json \
  > experiments/results/stage-trace.json
backend/.venv/bin/python experiments/summarize_worker_trial.py live-worker-recovery \
  /path/to/ed04-vm.log \
  > experiments/results/live-worker-recovery.json
```

`parallel` 核对单、双、双、单的顺序、两种模式下的 Worker 集合、终态和每条计时提交的唯一首次尝试。吞吐量取同模式总提交数除以各批耗时之和。排队从评测创建计至首次领取，响应从评测创建计至终态更新时间。预热记录保留在原始数据中。当前版 ED-03 JSON 记录包含同一负载指纹、Worker 阶段时长和执行内存，复算时同时核对负载并输出各批阶段均值。记录可从隔离来宾串口的 `parallel_verified` 事件提取其 `result` 对象。

预填队列记录使用同一 `parallel` 命令。先通过现有 outbox 将每批消息全数发送到零消费者的 RabbitMQ 队列，再启动对应的 Worker。吞吐计时覆盖 Worker 启动至观察到最后一个终态，预填耗时单列。预填模式的排队与响应均从释放 Worker 的时刻起算。运行阶段的重叠取同一来宾时钟上的工件就绪至工厂返回区间。

`worker-recovery` 核对首次尝试的清理、接任 Worker 的清理与结果回报，以及最终通过。输出的耗时从评测创建计至终态更新时间。原始记录未提供可用于计算故障发生至重新领取的精确时间戳。

`live-worker-recovery` 从独立来宾的 ED-04 串口记录读取当前版实验。核对活跃沙箱中的 Worker 退出、旧尝试停止确认、新 Worker 领取和唯一终态，以及旧租约回报的 HTTP 409。用实验端同一单调时钟记录故障信号到各次观测的耗时。协调器本进程的提交时间用于计算停止确认至重领、重领至提交的间隔。该命令复算已有记录，不启动故障注入。

`stage-trace` 取 `ready_short` 批次的一条通过评测，将评测、尝试、阶段采样和最终报告按关联标识对齐。数据库的建单、领取和终态更新时间使用同一数据库时钟。首次及上一次采样都以第一条单调时钟采样为起点。阶段转换仅能定位到采样之间，首条采样没有较早的边界。CPU 时间和内存取最终执行报告。

各摘要记录输入文件的 SHA-256，不包含 Worker、评测或提交标识。脚本从归档计算结果，原始快照、实验受控条件及适用范围仍以对应归档为准。复算期间不会启动判题、注入故障或修改归档文件。

## 采集当前版本的评测时间线

在已准备的隔离实验环境中，从现有启动命令分别为协调器设置
`RUST_LOG=kf_coordinator::attempt=debug`、为普通 Worker 的 `serve` 设置
`RUST_LOG=kf_worker::attempt=debug`。将两个进程的标准错误按节点分别保存到忽略的目录。
使用 JSON 行的 `target` 过滤对应观测，其余行可能是原有诊断输出。

- 按 `evaluation_id`、`attempt_id`、`worker_id` 和 `fencing_version` 关联记录。
  同一 Worker 内使用 `stage` 和从零开始的 `case_index` 区分编译与各测试点。
  协调器的 `sequence` 来自实际提交的记录，重复确认沿用原序号。
- Worker 的 `elapsed_us` 从当前领取进入 Worker 执行入口算起。阶段准备开始在
  阶段上报被确认之后，工件准备完成在验证执行请求之后。工件准备失败时可见起点，
  该阶段不会发出 `execution_inputs_ready`。`execution_rpc_finished` 的
  `duration_us` 覆盖工厂请求往返，包含工厂分配与回收等开销。
- `answer_compared` 的 `duration_us` 仅统计真实输出与标准答案的字节比较。
  自测、非零退出、取消及读取标准答案失败等路径不产生该项。
  `staging_cleanup_finished` 记录 Worker 暂存工件清理。执行清理以协调器提交的状态为准。
- 每次回传单独记录 `report_send_started` 与 `report_send_finished`。
  回传结束的 `success` 记录该次是否收到 HTTP 204。最终判决从持久化结果读取。
  用本节点的单调微秒值计算耗时，用各节点的墙钟时间作对照。

这组字段按允许列表生成，仅含标识、边界、耗时与确认结果。归档时按实验要求处理关联标识。
