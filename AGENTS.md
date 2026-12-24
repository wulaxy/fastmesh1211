# FastMesh Agent 路由

先读与任务匹配的 skill，不要一次吞全部：

- 安装、连接、更新、卸载、连不上排查 → `skills/fastmesh-setup/SKILL.md`
- 看屏幕、点按钮、打字、窗口、被主人抢鼠标 → `skills/fastmesh-desktop/SKILL.md`
- 执行命令、读写文件、传文件、进程 → `skills/fastmesh-host-io/SKILL.md`

接入包一份源（`agentkit/SOURCE.md`）按模块渲染四份：
gui / gui+shell / gui+fs / full。按 Agent 缺什么选，只缺哪条
通道加哪个模块；包内 SKILL.md 只含已授予模块的纪律。

共同纪律（0.10.38 仪式削减 + 0.10.39 效率）：直接表达意图动手，不用登记。观察一趟：snapshot 成功即探活（不连环 health），元素优先（`observe`/`include=elements`，不带截图），截图只在 UIA 不够/需看画面时，先 low 档或 ROI 裁剪、再 standard 960/q60、看不清才 high；多步确定性工作一个脚本/sequence 一趟做完只回紧凑摘要，不逐个调用；timeline/stats/snapshot 默认瘦身、detail=1/include 按需取全；写响应 slim result，活动服务端推导不自报。
每个受控写操作服务端执行前自动建 Operation（身份+详细设置能力
准入）；小操作优先意图车道（`intent` 工具）L1/L2 都不需任务，
提交/支付/删除/发送升级 L3 主人面板确认绑定精确参数，通用
click/type 永远不是 L1。显式 Task（`protocol_task` start）只
用于子任务/长目标/主人看进度；带错 task_id 被拒不降级。可选
`set_intent` 一句话上气泡，不带不罚。读 result 维度与
verification_category，HTTP 200 不等于成功，验证不足不是确认；
结果不明时自己观察实际界面／文件确认，不盲目重试，只在时间线
留一条普通记录。活动由服务端从操作推导，状态只报能
证明的，不编造「思考中」；session 自动分组只是展示、不是
任务。接口细节以 `docs/API.md` 为准（协议长文在 `docs/API-details.md`），完整指南 `docs/AGENTS.md`。

0.11.30 新增：**L0 无变化探测**——`snapshot(probe=True)` / `observe(probe=True)`（HTTP `?probe=1&since=<snapshot_id>`）在桌面核心状态与元素树都没变时只回约 250B 的 `{unchanged:true, version, snapshot_id, control}`，任何变化回完整响应/差量；**复合序列**——`act_sequence` 除动作步（`element_click` 选择器即 find+click）外支持 `wait(condition, timeout)` 与 `verify(after, wait_ms)` 步骤，失败停在 `stopped_at`（`WAIT_TIMEOUT` / `VERIFY_NOT_CONFIRMED`），不重放。MCP 工具组：`core` 默认 9 个，`advanced` 规范扩展，`all`=core+advanced（35 个，旧别名移到 `legacy`），`everything` 才含全部 61 个；`gui|core|...` 可加 `+legacy` 取回旧工具名。

身份：只有设备绑定（内网设备 POST /device/register 申请、
主人面板批准后即以该 Agent 身份连接；没有密钥这回事，
FASTMESH1211_AGENT_ID 必须与绑定一致），服务端靠来源认人。任务归创建者所有，
别的 Agent 只能读、写了 403 TASK_NOT_OWNED；GUI 租约绑
actor+instance（不绑任务），409 GUI_BUSY 带持有者名字/实例
（空闲 5 分钟自动释放，不要重试循环）；423 是主人接管（等
恢复，租约已收回）。派活注入：父 Agent 先登记显式任务，把 task_id 传给同
身份子代理；子代理以 parent_task_id 建子任务（带
claimed_actor_id 自报标识，只作追溯不作授权），自己的写操作
挂子任务，收尾完成子任务；父任务在子任务未收尾时
不能完成。

详细设置（显示名/能力勾选）只能主人在
面板改；没勾的能力执行前 403，不要换接口绕过。

虚拟剪贴板：优先用自己的 `/clipboard/virtual`（SDK virtual_clipboard_*），不碰主人系统剪贴板；paste 临时借用后恢复。copy_reply 自动存入自己的虚拟槽。

**Exchange**：电脑 `exchange_dir` 下建自己的
`exchange/<你的 agent id>/{build,deploy,transfer,tmp,agentkit}`，
自己机器上镜像一份；协作文件放 `exchange/shared/` 写清给谁，
不动别人的文件夹。
