# FastMesh1211 — Agent 接入指南

给个人 Agent 的私有内网接口。电脑端装 FastMesh1211 服务，Agent 侧
只需要能发 HTTP 请求并进入同一张私有内网。本文写给 Agent 和接入者，
简洁可执行；接口细节见 [API.md](API.md)，技能版见根目录
[SKILL.md](../skills/SKILL.md)。

## 方案三层

1. **Overlay VPN 组内网**：Tailscale、ZeroTier、WireGuard、Headscale
   任选，把 Agent 所在机器和目标电脑放进同一张私有虚拟内网。
2. **FastAPI 只绑内网**：服务只监听内网地址（或回环），公网不开
   端口；设备绑定鉴权（主人批准）+ 来源 IP 白名单。
3. **SSH 兜底**：服务停了，SSH 登录后 `schtasks /run /tn FastMesh1211`
   唤醒计划任务，再探活。

不绑平台：云端助理、自托管 Agent、MCP 客户端、脚本都能接入。

接入包一份源（`agentkit/SOURCE.md`）按模块渲染四份，面板
「接入 Agent」页分别导出到交换文件夹：**GUI 版**
`FastMesh-AgentKit-GUI.zip` 给已有官方工具+SSH、只缺桌面
GUI 的 Agent；**GUI+Shell / GUI+文件版**给只缺一条通道的；
**全量版** `FastMesh-AgentKit-Full.zip` 给没有官方工具、
全部走 FastMesh 的。按缺什么选，模块集绑定时由主人定，
模型不自报；包内 SKILL.md 只含已授予模块，不为别人的
能力付 token。连接与绑定规矩四份相同。

## Agent 侧接入步骤

1. 加入与电脑相同的 overlay 内网，确认能 ping 通电脑的内网地址。
2. 配置环境变量（模板见 `examples/.env.example`）：

   ```bash
   export FASTMESH1211_URL="http://100.x.y.z:8001"   # 占位符，换成电脑内网地址
   export FASTMESH1211_AGENT_ID="<你的 agent id>"
   ```

   没有密钥：设备绑定是唯一的认证。配好 URL+AGENT_ID 后
   POST /device/register 申请，主人在面板「接入 Agent」页
   批准（绑定到身份并勾能力），之后连接即身份；批准前零
   权限（只能申请和查状态），被拒不要反复申请。身份靠绑定
   证明，配置 id 与绑定不一致返回 403。任务归创建者所有，
   别的 Agent 写它返回 403 `TASK_NOT_OWNED`；写操作不用登记，
   服务端执行前自动记 Operation，显式任务只用于子任务/长目标，
   带错 task_id 被拒不降级。GUI 租约绑 actor+instance，409
   `GUI_BUSY` 带持有者名字/实例（空闲 5 分钟自动释放）。先
   `GET /agents/me` 确认自己是谁，`GET /agents` 看其他
   Agent 的上次请求/当前任务/租约（没有假在线状态）。
3. 开工直接 `GET /snapshot`（成功即探活，不要 health+snapshot 连环查）；`/health` 只用于连通性诊断。
4. 选一种调用方式：
   - Python 客户端：`pip install .` 后用
     `fastmesh1211.client.FastMesh1211Client`（自动读上面两个变量）。
   - 命令行：`fastmesh1211-client health|state|windows|...`；紧凑三组
     `snapshot` / `observe [关键词]` / `act` / `act-sequence`（默认紧凑文本，
     `--json` 单行紧凑 JSON，`--raw` 原始完整 JSON；差量状态文件按 agent+session
     分开，`--no-state` 关闭）。接入包内 `cli.py` 用完整路径运行，不假设 PATH。
   - MCP：`pip install ".[mcp]"` 后启动 `fastmesh1211-mcp`（stdio），
     配置示例见 `examples/mcp.json`。工具按模块裁剪：
     gui=observe/act/act_sequence/intent/wait_for/wait_event/screenshot，
     shell=exec，fs=file；`FASTMESH1211_MCP_TOOLS=gui|gui+shell|gui+fs|
     gui+shell+fs|core|advanced|legacy|all|everything`（默认 core=
     gui+shell+fs；advanced=规范扩展工具；all=core+advanced 共 35 个；
     legacy=旧别名 26 个；模块组可加 `+legacy` 取回旧名；
     everything=全部 61 个）。有官方工具+SSH 用 gui，只缺哪条通道
     加哪个模块；绑定时由主人定，模型不自报；裁剪只省 token，
     服务端校验不变。
   - 裸 HTTP：任何语言发请求即可（绑定认来源），带头
     `X-FastMesh-Agent-Id: <你的 id>` 防串身份。

隧道可能很慢，单请求数秒正常；超时设长，不要紧密重试，不要并行传文件。

## 接口速查

| 用途 | 接口 |
|---|---|
| 探活 / 系统信息 | `GET /health` · `GET /system` |
| 一次拿全状态 | `GET /snapshot`（瘦身默认：前台窗口+window_count（全量 include=windows/detail=1）/焦点/接管 epoch/桌面状态/租约/活动；`include=elements,screenshot` 一次观察，SDK `observe()`；`system_detail/capabilities/monitors`、`events=N` 按需；`probe=1&since=<snapshot_id>` 无变化只回约 250B `{unchanged:true}`） |
| 等条件成立 | `POST /wait`（窗口出现/消失、元素存在、软件事件、接管状态变化；服务端长轮询代替反复查） |
| 执行命令 / 查任务 | `POST /exec` · `POST /exec/stream`（NDJSON 实时输出） · `GET /tasks/{task_id}` |
| 文件 | `POST /files/upload-raw` · `GET /files/download`（支持 Range 续传） · `GET /files/list` · `GET /files/stat` · 分片续传 `/files/upload-session/*` · zip 批量 `upload-archive` / `download-archive` |
| 截图 | `POST /screenshot`（元素优先、能不截就不截；要截先 `detail=low` 640/q50 或 `roi=x,y,w,h` 裁剪，再 standard 960/q60，看不清才 `detail=high` q85；显式 max_width/quality 优先） |
| 意图车道（小操作优先） | `POST /intent`（L1/L2 都不需任务，自动记 Operation+验证+diff；提交/支付/删除/发送语义升级 L3 面板确认绑定精确参数）（能力清单在 snapshot 紧凑 capabilities 里，注册表查询不在默认流程） |
| 操作记录/活动 | `GET /protocol/operations` · `GET /protocol/activity`（推导活动）· `GET /protocol/sessions`（自动分组，非任务）· 显式任务 `POST /protocol/tasks`（可选，子任务/长目标才建） |
| 窗口 | `GET /gui/windows` · `POST /gui/focus`（桌面状态在 `/snapshot` 的 `desktop_state` 里） |
| 元素定位 | `GET /gui/elements` · `POST /gui/element/click` · `POST /gui/element/focus`（UI Automation，优先于坐标） |
| 输入 | `POST /gui/click` · `type` · `key` · `scroll` · `drag` · `move` · `POST /gui/sequence`（有序批量，一次往返） · `POST /act/sequence`（复合步：find+click→wait→verify，失败停在该步） |
| 剪贴板 / 启动 | `GET|POST /gui/clipboard` · `POST /gui/launch` |
| 详细设置 | 显示名+能力勾选（desktop_gui/exec/file_read/file_write/clipboard/intent_l1/intent_l2/l3_request/agent_admin）+可选到期/IP 绑定，只能主人在面板改；没勾的能力执行前 403 `CAPABILITY_DENIED`，不要绕。`GET /agents/me` 看自己的勾选 |
| 接管状态 | `GET /gui/control-state` · `GET /gui/wait-resume?timeout=60`（长轮询等主人恢复） |
| 软件事件 | `GET /events/wait?source=trae-cn&type=trae.task_stop&timeout=300`（等 Trae 任务完成） · `GET /events?since=` · `GET /events/adapters` |

除申请绑定与查绑定状态外都要已绑定设备；来源 IP 不在
白名单且未绑定返回 403，白名单内未绑定返回 401 带指引。

隧道往返很贵（单请求约 0.3–0.7 秒，新建连接再多约 0.5 秒握手），
所以：复用同一条 keep-alive 连接；开工先 `GET /snapshot` 一次拿全，
不要连环查 system/windows/control-state/events；多步确定性工作（命令/文件/探活混合也一样）写成一个脚本一趟跑完、只回紧凑摘要（计数/差异/退出码/尾部），不要逐个调用贴原始输出；一串确定的输入
（点、打字、按键、等待）用 `POST /gui/sequence` 一次提交，全部
先校验、本地顺序执行，主人抢控制会中止剩余并报告停在哪一步；
桌面操作响应自带 `state`（epoch/前台窗口/光标），不用再查。
等窗口/元素出现用 `POST /wait` 一次长轮询，不要循环查；
复合 GUI 流程一趟 `POST /act/sequence`：`element_click` 选择器即
find+click，`wait` 步等条件（超时停在该步 `WAIT_TIMEOUT`），
`verify` 步验 after 谓词（未确认停在该步 `VERIFY_NOT_CONFIRMED`），
每步重查租约、失败不重放。
重复确认状态用 L0：`GET /snapshot?probe=1&since=<snapshot_id>` /
`GET /observe?probe=1&since=<snapshot_id>`（SDK `snapshot(probe=True)`
/ `observe(probe=True)` 自动续用基线），无变化只回约 250B 的
`{unchanged:true, version, snapshot_id}`（新 id 可继续探测），
有变化才回完整响应或差量。
sequence/launch 带 `request_id` 重试安全：返回原结果不重跑，
状态 interrupted/unknown 如实报告（unknown 先截图确认再决定）。
GUI 操作服务端串行执行；跨 Agent 由 GUI 租约仲裁，别人持有时
立即返回带持有者信息的 `409 GUI_BUSY`（不要重试循环）。
把 snapshot/截图时的 epoch 带在后续 GUI 操作的 `expected_epoch`
里：主人接管/恢复后 epoch 会变，过期操作返回 409 `STALE_EPOCH`，
这时重新截图确认，不要沿用旧坐标。响应头
`X-FastMesh-Processing-Ms` 是服务端处理耗时，总耗时减它就是网络。

派活给本机软件后不要定时截图抽查完成状态：先
`GET /events?limit=1` 记下 `latest_id`，再长轮询等完成事件
（超时就再等一轮）。适配器与事件：Trae CN
`source=trae-cn&type=trae.task_stop`（`trae.notification` 还会在
等待主人确认时触发）、Claude Code `claude.task_stop` /
`claude.notification`、Codex `codex.task_stop`、Cursor
`cursor.task_stop`（payload 里 status 区分完成/中止/出错）、
WorkBuddy `workbuddy.task_stop` / `workbuddy.notification`、
MiniMax Code `minimax.task_stop` / `minimax.notification`
（等待批准）、OpenCode `opencode.session_idle` /
`opencode.session_error`。豆包没有本地钩子接口，适配器只报告
暂不支持，不会产生事件。
适配器在面板「监听」页开关。注意 Trae 只写 hooks.json 不生效：
还要在 Trae 设置 > Hooks 里启用「已配置的 Hooks」（点安全警示
的启用）并选「本地自动运行」，且只对之后新开的会话生效；
事件一直不来先查这里。Codex 的 notify 是单值配置，已被占用时
适配器报 conflict 且拒绝启用，不会覆盖。

## GUI 操作流程

1. 先 `GET /snapshot`，看 `desktop_state.state`。`locked` 或 `secure_desktop_or_unavailable`
   （UAC 安全桌面/锁屏）立即停，等主人解锁或点确认。**不绕过 UAC、
   锁屏和管理员窗口**，这是系统设计，任何 Agent 都绕不过。
2. `GET /gui/windows` 找目标窗口，看 `rect`/`minimized`/`foreground`。
3. `POST /gui/focus` 还原并置前台（藏托盘的窗口也能还原）。
4. 优先元素定位：`GET /gui/elements` 枚举窗口元素树，
   `POST /gui/element/click|focus` 按 name/automation_id/control_type
   操作（404 无、409 多匹配给候选、403 管理员窗口）。
5. 元素能确认就不截图；必须看画面时先 low 档或 ROI 裁剪、
   再 standard、看不清才 high。确认后再 `click`/`type`/`key`，
   不盲打；坐标点击是 UIA 找不到元素时的兜底。
6. 每步后验证结果（元素或截图）；坐标是物理像素。
7. 收尾恢复原状：切回主人原来的窗口、关掉自己开的测试窗口、
   恢复改过的剪贴板。
8. 前台是管理员权限窗口时，普通权限服务的鼠标/键盘/切窗会被
   Windows UIPI 挡住。先请主人最小化它，或点一下目标窗口。

## 主人抢鼠标键盘时（USER_TAKEOVER）

顶部气泡：主体只写谁负责 · 任务短名（如「Muse · 子代理·面板优化」），
上边框断口是运行时长、下边框断口是当前操作；圆点看任务状态（绿运行、
蓝等待、红受阻/失败、灰过期），边框/底色看应用状态（蓝正常、
绿已恢复、红已暂停/锁定），空闲隐藏；任务名只取
短标签，路径、链接、密钥类内容不进气泡，细节在面板；只有鼠标键盘接管时气泡周围闪蓝光。主人
在 Agent 接管期间动鼠标键盘，FastMesh 会立刻暂停 Agent：鼠标、
键盘、切窗、启动、写剪贴板等接口返回 HTTP 423，
`code: "USER_TAKEOVER"`，并带明确 `instruction`。

Agent 收到后必须：**立即停止桌面输入，不要重试**；用
`GET /gui/wait-resume?timeout=60` 长轮询等待（返回
`resumed: false` 就再调一次）。等了一阵还没恢复时，可以调用
一次 `POST /gui/request-resume`（可带简短 `reason`）申请恢复：
气泡不进屏幕捕获，主人在 UU 等远程桌面里看不见也点不了，
申请会在电脑上弹一个能看见的窗口让他点「允许继续/暂不允许」。
被拒绝或冷却中（拒绝 5 分钟、关闭 1 分钟）就继续等，
不要反复申请。主人点气泡、托盘菜单或弹窗允许后恢复，
**恢复后先截图重新确认界面状态，不要沿用旧坐标**。锁定期间文件/命令/只读接口仍可用，响应带
`X-FastMesh-Control-State` 头，但不要用它们绕过暂停。

## 命令执行安全

- `/exec` 无 shell，参数用 `args` 数组传，避免拼命令字符串。
- 长任务给足 `timeout`，用 `GET /tasks/{task_id}?wait=60` 长轮询
  等结果，不要反复查；快命令直接 `wait_seconds` 一次往返拿结果。
  任务落盘，服务重启后仍可查。重试怕重复执行就带 `request_id`：
  同 id 同请求返回原任务不重跑，同 id 不同请求 409。
- 需要实时进度用 `POST /exec/stream`（NDJSON：
  start/stdout/stderr/heartbeat/exit，每条带序号 `seq`）。带
  `request_id` 时断线不杀命令，重连带 `after_seq=<最后看到的
  seq>` 或查 `GET /tasks/{task_id}/events` 续传，不丢不重；
  不带 `request_id` 断开仍会杀掉命令。
- 开 GUI 程序用 `POST /gui/launch`（可等窗口出现）或
  `detached: true`，普通 exec 开 GUI 会因管道继承卡住。
- 删除、覆盖、安装、改系统设置等不可逆操作，先问主人；
  能放回收站就不永久删。做完汇报改了什么。

## 文件传输策略

- 小文件/代码：API 传，`gzip=1` 压缩；多文件打包 zip 一次传。
- 中等文件必须走隧道：分片续传上传（`/files/upload-session/*`，
  同 path+size+sha256 重新 init 即续传）+ Range 续传下载；
  Python 客户端/CLI 的 `upload`/`download` 自动处理。
- 大文件：不要硬走隧道。让电脑自己从网上下载（Agent 只发命令），
  或走主人批准的对象存储临时链接。反方向同理。
- 串行传，不并行；不可压缩文件压缩无收益，直接传。

## 故障恢复

- `/health` 不通：先查内网隧道；有 SSH 就
  `schtasks /run /tn FastMesh1211` 唤醒，等几秒再探活。
  不擅自加看门狗或防火墙规则。
- `401` 设备未绑定（先申请、等面板批准）、`403` 来源 IP
  不在白名单或身份不符：停下来告诉主人，不扫端口、不冒充别人。
- 截图报拒绝访问：多半锁屏或 UAC 安全桌面，查 `/snapshot` 的 `desktop_state` 后等主人。
- 点击/打字无反应：目标窗口可能未聚焦或为管理员窗口，
  按 GUI 流程重新确认。

**Exchange**：电脑 `exchange_dir` 下建自己的
`exchange/<你的 agent id>/{build,deploy,transfer,tmp,agentkit}`，
自己机器上镜像一份；协作文件放 `exchange/shared/` 写清给谁，
不动别人的文件夹。
