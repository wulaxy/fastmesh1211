# Token 优化改造清单

总原则（2026-12-18 主人定）：目的只有一个——降低每个成功任务的
累计输入 token，同时不降低成功率和安全；作用只有一个——让云端
Agent 以最低信息成本、安全地操作主人的 Windows 电脑。官方工具/
SSH 能做好的不重复做，Agent 间通信不归它管。只要满足目的和
作用，其余都可以舍弃。按第一性原理判断，不为功能丰富/可视化付费。
前提修正（主人）：不是所有 Agent 都有官方工具——A 类有官方+SSH，
B 类只有 FastMesh 一条通道。服务端能力不能按 A 类标准删，
模型可见工具应按 Agent 身份/能力裁剪，A 类不为 B 类能力付费。

目标：降低每个成功任务的累计输入 token，而不是只压单次返回。
核心判断：同一份观察结果留在上下文里会被后续每轮重复计费，
所以「少进上下文」比「单次返回更小」更重要。

## 基线（2026-12-18 实测）

| 观察方式 | 返回大小 | 一趟耗时中位数（含隧道） |
|---|---|---|
| 只查状态 snapshot | 4.8KB | 约 0.89s |
| 读元素 observe（58 个元素） | 21.9KB | 约 1.18s |
| 加低清截图 | 42.8KB | 约 2.11s |
| 加标准截图 | 69.7KB | 约 1.66s（样本少，波动大） |

估算口径：元素 JSON 约 5–8k token；截图 token 取决于尺寸与模型
分块方式，不按文件 KB 换算。隧道往返约 0.7–0.9s 是固定成本，
换语言动不了，不在本清单范围。

## P0 行为层（不改代码，先执行）

- [x] 差量观察默认开：SDK/MCP `observe()` 自动带上次基线
      `since`，只回变化；`since=""` 强制全量（基线不在上下文时）；
      语义过滤观察不覆盖基线。（2026-12-18 落地，未部署）
- [x] 多步打包：确定性步骤用一个 sequence / act_sequence 一趟做完，
      中间不回模型判断；失败停在失败步并回当前状态，不盲目重试。
      （0.11.30：`act_sequence` 新增 `wait` / `verify` 步，
      `find → click → wait → verify` 一趟完成，超时/未确认即停。）
- [ ] 截图预算：默认不截；UIA 找不到、视觉含糊、状态异常、
      高风险确认才截。先低清或 ROI 裁剪，局部小字直接截局部原图。
      （使用侧约定；服务端已支持 `screenshot?brief=1` 只回摘要，
      完整图按 `result_id` 取。）
- [ ] 工具输出只回摘要：命令输出、搜索结果、列表只取需要的字段
      和条数，原始大块不进上下文；需要细节再按需取。
- [ ] 记忆与文件检索限量：窄查询、小结果数，先定位再读段落。

预期：GUI 任务模型调用次数降 20–60%，观察结果堆积明显减少。

## P1 服务端（FastMesh 代码）

- [x] 语义查询接口：服务端按 role / name_contains / visible /
      enabled 过滤元素，只回候选和 element_ref，不回整棵树。
      估算单次 UIA 返回省 40–80%。难度：中。
- [x] 三层观察：L0=snapshot 状态摘要（只判要不要行动）、
      L1=observe 语义过滤候选（定位操作直接进 L1，不先 L0）、
      L2=observe 全量树仅排错。映射已成立，缺 L0 unchanged
      只回 version 与调用策略实测。难度：中。
      （0.11.30：`/snapshot`、`/observe` 支持 `probe=1&since=`，
      核心摘要未变只回约 303B，`unchanged: true`；
      实测 5 次重查合计 1515B，旧形状约 7910B。）
- [x] 元素载荷瘦身：删 null / 空串 / 默认值，共享窗口元数据去重，
      长文本给前缀+长度、候选冲突时再读全文（防同名按钮误判）。
      估算 UIA 返回省 10–30%。难度：低。
      实测（2026-12-18，58 元素样本）：12043 → 8413 字节（-30%）；
      全量单测 475 passed。未部署、未推送，等主人确认。
- [x] 复合 sequence 步骤：find → click → wait → verify 在服务端
      一步完成，带前置条件、超时、失败定位；有副作用的动作
      不自动重放。难度：中高。
      （0.11.30：`act_sequence` 的 `wait` 步走 `waitcond`，
      `verify` 步走 after 谓词；总预算 ≤30s。）
- [x] progress 搭载瘦身：snapshot 默认只回 running（无输出尾巴、
      无已完成历史），`include=progress` 回全量；已完成任务永不带
      尾巴。实测（2026-12-18）：旧形状占 snapshot 7.9KB 中的
      约 4.6KB，每次调用重复进上下文。（未部署）
- [x] Token 观测统计（服务端账本）：按 agent 记录观察次数、
      full/delta/filtered/reset、返回/总元素、元素载荷字节、
      截图次数，`GET /protocol/stats` 的 observe_stats。
      宿主侧模型 usage 已接 `POST /protocol/usage`（按 task_id
      累计 input/cached/output tokens，仅作账本，不参与授权），
      与 `GET /protocol/stats` 的 usage_stats（wait_events vs
      poll_events、observes、screenshots）一并对账；
      最终验收数仍以宿主侧真实模型 usage 为准。（2026-12-24 补，未部署）
- [x] snapshot 静态字段清理：agent 只回身份（全量在
      /agents/me）、compact capabilities 只留 snapshot_include
      + intent_lanes、desktop_state 不再重复前台窗口、
      activity 省空字段。差量自适应：变化 ≥80% 元素时回全量
      重同步，不硬撑差量。（2026-12-18，未部署）

## P2 架构层（评估后做）

- [x] 工具结果生命周期：完整 JSON / 截图存服务端，上下文只留
      摘要 + result_id，需要时按 ID 取。历史结果占用估算省
      70–95%。注：上下文里旧结果的淘汰是客户端系统层行为，
      服务端只能配合提供摘要与引用。
      （0.11.30：`observe?brief=1`、`screenshot?brief=1` →
      `GET /results/{result_id}`，TTL 10 分钟、8MB/条、48MB 总量；
      实测 observe 摘要 901B vs 全量 14972B。）
- [x] 工具定义瘦身：能力入口合并、描述只写功能与副作用，
      按需暴露。估算 schema 部分省 20–60%。
      （0.11.30：MCP 新增 `legacy` 组，`all` 只含 core+advanced；
      `all` 描述 7493B → 4905B（−34.5%），core 1792B ≤ 2000B 预算。）
- [x] 确定性逻辑下沉：差量计算、元素过滤、等待、校验全在
      服务端，不消耗模型推理；模型只做理解与决策。
      （差量 / 语义过滤 / `wait_for` / after 谓词 / `act_sequence`
      wait+verify 均已在服务端；L0 探测只回摘要。）
- [ ] 后台事件驱动：无新信息不唤醒，多项整理合并一次执行，
      后台用独立小上下文。注：系统级后台不在 FastMesh 内，
      此项是使用侧约定。（服务端侧已提供 `/events/wait` 与
      `act_sequence` 的 `wait` 步；不打算在服务内做调度器。）

- [x] 信箱 + 跨 Agent 委派全删（2026-12-18 主人确认：SSH
      全通、Agent 间通信改走对话转交）：服务端模块、面板页、
      MCP mail 工具（核心 8→7）、snapshot/响应头未读搭载、
      skills/agentkit 巡查与四词约定全部移除；子任务树保留。

## 不做

- 为省 token 重构语言（Go/Rust）：省的是毫秒不是 token；
  原生小助手优化 UIA 批量读取与截图是性能项，另行评估。
- 极端短键名：收益小、伤可调试性，排在语义过滤与差量之后。
- 按截图文件 KB 估算 token：口径错误，按尺寸档位管理即可。

## 验收指标

- 每成功任务累计输入 token（核心指标）：`POST /protocol/usage`
  上报后由 `GET /protocol/stats` 的 `usage_stats.per_task` 汇总，
  对比固定基准任务优化前后 input/cached。
- 每次观察返回字节中位数、差量命中率：`observe_stats`
  （`element_payload_bytes / observes`、`delta_hit_rate`）。
- 每 GUI 任务截图次数、模型调用次数：`usage_stats.totals.screenshots`
  与 `observe_stats.totals.screenshots`；后台唤醒看
  `wait_events` 与 `poll_events` 之比（优化后应 wait 增、poll 降）。
- 失败重试消耗（防信息不足导致多观察，越压越贵）
- 基线口径（2026-12-18 实测）：snapshot 4.8KB、observe(58 元素)
  21.9KB、低清截图 42.8KB、标准截图 69.7KB；服务端调用结构
  `agent.log` 实测 `/events` 315 次、`/events/wait` 0 次。

## GPT+Claude 共识（2026-12-18，按总原则复审）

- 最小核心两个原语：observe（UIA 语义查询）+ act/ui_execute
  （动作+有限序列+服务端阻塞等待+验证，自动回差量）。
  不可替代性：服务常驻交互会话（SSH 非交互会话碰不到桌面）、
  官方工具只有像素没有结构/差量/语义过滤、act 是安全强制的
  唯一咽喉（stale/L3/接管/租约/幂等）。
- exec/文件/窗口/剪贴板移出 FastMesh（SSH+官方）；snapshot
  审查是否删除；面板/气泡降级到只剩批准与急停（待主人拍板，
  与他此前气泡/面板偏好冲突）；UI-only 字段（intent 等模型
  自报）删；错误只回状态+一句下一步；等待全走服务端阻塞。
- L3 性质：SSH 全通后 L3 只防诚实失误、防不了注入，二选一
  写明边界或给 SSH 加限制。
- 验收：固定基准任务比每成功任务累计 input token + 成功率
  + 安全失败；字段/概念指不出改变下一步动作或安全强制的就删。
- 前提修正后共识：服务端保留能力全集，模型可见工具按
  Agent 缺什么裁剪（gui/shell/fs 三模块，绑定时定、默认 gui；
  本地编码 Agent 只拿 gui）。接入包一份源按模块渲染，
  A 类前缀 token 须与删掉 shell/fs 代码时一字不差。
  裁剪只管 token，服务端每次调用仍校验授权；工具列表
  会话内稳定防缓存失效。授予 shell = 完整信任，单独明确授予。

- 模块裁剪已落地：MCP gui=1018B 描述 vs core=1390B（-27%），
  gui+shell=1261B，gui+fs=1147B；默认 core 兼容不变。
  act/act_sequence 带基线自动回差量，省跟随 observe 一轮。

## 实测（0.11.30，scripts/bench_token.py 固定场景）

假 58 元素桌面，独立临时配置绑定 127.0.0.1→bench；对比
`9f7c36f`（0.11.29 基线）与当前树，单位：响应字节。

| 场景 | 0.11.29 | 0.11.30 |
|---|---|---|
| snapshot | 1584 | 1584 |
| observe 全量 58 元素 | 14972 | 14972 |
| observe 空 delta | 1658 | 1658 |
| 5 次 probe 重查 | 每趟约 1582 | 每趟 303 |
| observe brief 摘要 | 无（14974 全量） | 901（+ `/results` 取回 14972） |
| 固定步骤合计（不含按需取回） | 41099 | 20630（−50%） |
| MCP `all` 描述 | 7493 | 4905（−34.5%） |
| `docs/API.md` | 42464 | 36910 |

说明：基准脚本里的 full/delta 路径两版一致，收益来自 L0 探测与
工具结果生命周期；低于 2KB 的响应自动 gzip 未计入，实际计费
按模型分词换算为准。`/protocol/usage` 账本保留，用于线上验收
每成功任务累计输入 token。

## 取舍记录（0.11.30）

- `/observe` 默认仍回全量（兼容旧客户端），由 `brief=1`、`probe=1`
  与语义过滤按需瘦身；未把全量设为默认。
- 显式 Task 层与会话分组未删；`legacy` 工具组保留旧别名，
  方便迁移，`all` 不再包含。
- 用量账本 `/protocol/usage` 未删，因为它是验收主口径。

## 实测（0.11.31，紧凑 CLI 固定样本）

固定样本来自 `tests/unit/test_cli_compact.py`（同一份原始响应 JSON；
改前为旧式 `indent=2` 完整输出，单位：字节，含末尾换行）。

| 场景 | 改前 raw | 默认紧凑文本 | `--json` |
|---|---:|---:|---:|
| snapshot | 1323 | 123 | 179 |
| observe 关键词（25 候选，截 20） | 6792 | 1092 | 2211 |
| observe 差量 | 911 | 134 | 256 |
| act | 1072 | 51 | 72 |
| act --delta | 1072 | 135 | 250 |
| act-sequence | 1214 | 51 | 72 |
| 合计 | 12384 | 1586（−87.2%） | 3040（−75.5%） |

说明：默认与 `--json` 都只含整形字段；`--raw` 仍是完整原始 JSON，
对应表中“改前”体积。
