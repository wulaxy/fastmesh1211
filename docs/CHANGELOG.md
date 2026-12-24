# Changelog

## 0.11.31

- 连接器式紧凑 CLI（`cli.py`，接入包内置）：新增 `snapshot` / `observe` /
  `act` / `act-sequence`，默认紧凑文本，`--json` 单行紧凑 JSON，`--raw`
  完整原始 JSON。`snapshot` 只回版本/前台窗口标题进程/epoch/租约持有者/
  activity/window_count，`--detail` 才带 capabilities/system/exchange；
  `observe [关键词]` 有关键词走语义过滤（matched/total + 最多 20 个候选
  ref/name/role/enabled/rect），无关键词走差量且默认不带截图；
  `act`/`act-sequence` 输入走文件或 stdin，自动生成 request_id，只回
  executed/effect/epoch/新 snapshot_id，`--delta` 才带差量。
- 差量状态文件：按 agent+session（`FASTMESH1211_SESSION`，默认 main）
  分开，保存 snapshot_id/epoch/窗口标识，原子写入；基线失效服务端 reset
  全量后自动更新；`--no-state` 关闭。无常驻进程、无守护。
- 安全与错误：身份仅 `FASTMESH1211_URL` + `FASTMESH1211_AGENT_ID`；
  错误一行 `code`+`recovery`、退出码非零，错误不带 URL；超时/结果不明
  只回 request_id（+task_id）和一句恢复指引，不自动重试。
- AgentKit：四版接入包内置可独立运行的 `cli.py`；技能文档改为完整路径
  调用方式，删除旧的手拼请求说明；新增输出整形与状态文件单测、固定样本
  改前改后字节对比。版本号全处对齐 0.11.31。

## 0.11.30

- Token 优化续篇：
  - L0 unchanged 探测：`/snapshot`、`/observe` 支持 `probe=1&since=<snapshot_id>`，核心状态未变时只回约 300B 摘要（`unchanged: true`、`diff_mode: "unchanged"`），元素/截图请求不短路；探测记录 5 分钟 TTL、按身份隔离。
  - 复合 `act_sequence` 步骤：新增 `wait`（等待条件，超时即停 `WAIT_TIMEOUT`）与 `verify`（after 谓词，未确认即停 `VERIFY_NOT_CONFIRMED`），`find → click → wait → verify` 一趟完成、失败停在失败步并回当前状态；有副作用动作不自动重放。
  - 工具结果生命周期：`GET /observe?brief=1` 与 `GET /screenshot?brief=1` 只回摘要与 `result_id`，完整载荷存服务端（10 分钟 TTL、单条 8MB、总计 48MB、128 条上限），需要时 `GET /results/{result_id}` 取回（按身份隔离）。
  - MCP 工具分组瘦身：新增 `legacy` 组，`all` 改为 core+advanced（描述约 4.9KB，较此前 −34%）；`gui/shell/fs` 模块组可加 `+legacy`；新增 `result_get` 工具。
  - 文档瘦身：`docs/API.md` 拆分长文到 `docs/API-details.md`（约 42KB → 37KB），补 0.11.30 接口口径。
- 测试与脚本：集成脚本改用设备绑定头 `X-FastMesh-Agent-Id`；新增 `scripts/prune_task_backlog.py`（历史任务积压按时间保留最近 N 个）、`scripts/bench_token.py`（固定场景字节基准）。
- 仓库卫生：删除过时 `docs/AGENT.md` 与 `.bak-0.9.4` 残留；初始化 git 基线。

## 0.11.29

- 删除「需要你核对」：面板核对卡片/时间线红点/确认作废按钮、待核对队列与 reconcile 接口、needs_reconciliation 状态及对任务完成/关闭/父任务收尾的阻拦全部移除。
- 结果不明或验证未确认只留普通时间线日志（unknown／未自动确认），不进队列、不阻拦任务；旧待核对数据启动时自动清掉核对状态并保留日志。
- 幂等保护（同一 request_id 不重复执行）与 L3 事前审批保留；skills/agentkit/docs 文案同步现行做法。

## 0.11.28

- 监听链路：OpenCode 去重、WorkBuddy Stop 诊断、MCP wait_event/screenshot、events 异步长轮询、inbox 原子投递。
- 存储/面板/日志卫生、任务淘汰上限、token 用量账本、skills 短路由、接入包四版重建。
## 0.11.27

- 托盘退出无条件停止服务进程，失败弹窗告知；端口兜底校验后停止。
- 看门狗放弃后低频重试恢复。
- observe 语义过滤与元素载荷瘦身。


## 0.11.26

FastMesh：让云端 Agent 以最低信息成本、安全地操作主人的 Windows 电脑。私有内网接入，设备绑定批准，面板导出接入包。
