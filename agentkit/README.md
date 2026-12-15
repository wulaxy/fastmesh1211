# FastMesh Agent 接入包

把这个文件夹（或压缩包）拖给你的 AI Agent（Muse 等），它读完
START-HERE.md 和 AGENTS.md 就能学会连接并操作这台电脑。

**包里没有 Token、没有连接配置**，可以放心转发。

## 需要你提供给 Agent 的东西

1. 服务地址：电脑的内网 IP 加端口，如 http://100.x.y.z:8001
   （在 FastMesh 面板概览页能看到监听地址）
2. Agent ID：如 muse-1
3. 凭据二选一：设备绑定（推荐）——Agent 在内网里申请，
   你在面板「Agent 与接入」页批准，之后免 Token；或它自己
   的 Token——面板创建（一个 Agent 一份，身份卡勾能力）后
   单独递给它，不要发聊天/公开渠道。

通过环境变量给 Agent：FASTMESH1211_URL、FASTMESH1211_AGENT_ID
（Token 方式再加 FASTMESH1211_TOKEN）。细节见 CONNECT.md。

## 前提

- Agent 所在设备与电脑在同一个内网（Tailscale 等）里
- 电脑上 FastMesh 服务运行中（面板显示「运行中」）
- Token 方式还需允许 IP 名单里有 Agent 设备 IP；设备绑定
  批准后不用加名单

## 包内文件

- CONNECT.md：连接与 Agent 身份（先读这个）
- START-HERE.md：接入顺序
- AGENTS.md：路由到三份 skills（setup/desktop/host-io）
- install.py：合并 MCP 配置（不覆盖、Token 不进包）
- docs/AGENTS.md：完整接入指南
- docs/API.md：接口参考
- examples/：MCP 配置、Python 客户端、curl 示例
- mcp_server.py：MCP 适配器（核心工具按 schema 预算约 6.5KB，`FASTMESH1211_MCP_TOOLS=all` 全开）
- client.py：Python 客户端库

第一次连接先 GET /health，返回 {"status":"ok"} 即通。

主人抢鼠标键盘时 Agent 会被暂停（HTTP 423 `USER_TAKEOVER`）：
停止桌面输入，用 `/gui/wait-resume` 等主人恢复；等久了可调用
一次 `POST /gui/request-resume` 弹窗申请（远程桌面看不见气泡时用），
被拒就继续等、不要反复申请。恢复后先截图确认，不要沿用旧坐标。
细节见 SKILL.md。
