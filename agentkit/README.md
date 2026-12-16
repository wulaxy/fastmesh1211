# FastMesh Agent 接入包

把这个文件夹（或压缩包）拖给你的 AI Agent（Muse 等），它读完
START-HERE.md 和 AGENTS.md 就能学会连接并操作这台电脑。

**包里没有密钥、没有连接配置**，可以放心转发。

## 需要你提供给 Agent 的东西

1. 服务地址：电脑的内网 IP 加端口，如 http://100.x.y.z:8001
   （在 FastMesh 面板概览页能看到监听地址）
2. Agent ID：如 muse-1
3. 设备绑定：Agent 在内网里申请，你在面板「接入 Agent」
   页批准，之后它就以这个 Agent 身份连接。没有密钥要保管
   或递送。

通过环境变量给 Agent：FASTMESH1211_URL、FASTMESH1211_AGENT_ID。
细节见 CONNECT.md。

## 前提

- Agent 所在设备与电脑在同一个内网（Tailscale 等）里
- 电脑上 FastMesh 服务运行中（面板显示「运行中」）
- 设备绑定批准后不用加允许 IP 名单

## 包内文件

- CONNECT.md：连接与 Agent 身份（先读这个）
- START-HERE.md：接入顺序
- AGENTS.md：路由到三份 skills（setup/desktop/host-io）
- install.py：合并 MCP 配置（不覆盖、包内无秘密）
- docs/AGENTS.md：完整接入指南
- docs/API.md：接口参考
- examples/：MCP 配置、Python 客户端、curl 示例
- mcp_server.py：MCP 适配器（核心工具按 schema 预算约 6.5KB，`FASTMESH1211_MCP_TOOLS=all` 全开）
- client.py：Python 客户端库

第一次连接先申请绑定（POST /device/register），批准后
GET /snapshot 即通。未绑定设备除申请绑定和查状态外什么都访问不了。

主人抢鼠标键盘时 Agent 会被暂停（HTTP 423 `USER_TAKEOVER`）：
停止桌面输入，用 `/gui/wait-resume` 等主人恢复；等久了可调用
一次 `POST /gui/request-resume` 弹窗申请（远程桌面看不见气泡时用），
被拒就继续等、不要反复申请。恢复后先截图确认，不要沿用旧坐标。
细节见 SKILL.md。

**电脑上的 exchange（接入时建好）**：在电脑 `exchange_dir` 下建你自己的文件夹
`exchange/<你的 agent id>/`，内分 `build/ deploy/ transfer/ tmp/ agentkit/`：
`build/` 放构建产物，`deploy/` 放部署脚本和日志，`transfer/` 放要传给电脑或从电脑取的文件，
`tmp/` 放临时文件（用完清），`agentkit/` 放你取走的接入包副本。协作文件放
`exchange/shared/` 并写清给谁。自己的东西只放自己文件夹，不动别人的。

**信箱巡查（接入后必须设）**：两层一起设：平台**每 10 分钟定时任务**查信箱，再加一个**每 5 分钟轻量脚本探活**（只看 snapshot 的 mailbox_unread，有未读才唤醒你处理）。每次巡查：电脑在线就
`receive` 读未读、ack 打已读、该回就回（四词：收到/接受/完成/卡住）；
电脑离线或没有未读就静默，不打扰主人。任务做完也顺手查一次信箱。
探活失败先分清电脑关机还是服务死了，不要直接断定关机。

**你自己的 exchange 空间（接入时建好）**：在你自己机器上建镜像结构
`exchange/<你的 agent id>/`（内分 `build/ deploy/ transfer/ tmp/`）和
`exchange/shared/`。接入包解压、技能源文件都保管在
`exchange/<你的 agent id>/agentkit/`，按你平台方式注册技能，不要散落到别处。
电脑交换文件夹是源头：有新版时从电脑 `exchange` 取新接入包覆盖更新，
保持两边一致。你的工作文件先放自己 exchange；要给电脑或其他 Agent 的，
再传到电脑 exchange 的自己子目录，协作文件放电脑 `shared/` 写清给谁。
