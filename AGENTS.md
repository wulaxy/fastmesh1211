# FastMesh Agent 路由

先读与任务匹配的 skill，不要一次吞全部：

- 安装、连接、更新、卸载、连不上排查 → `skills/fastmesh-setup/SKILL.md`
- 看屏幕、点按钮、打字、窗口、被主人抢鼠标 → `skills/fastmesh-desktop/SKILL.md`
- 执行命令、读写文件、传文件、进程 → `skills/fastmesh-host-io/SKILL.md`

共同纪律：每个主人请求先 `protocol_task(action="start", title=...)`
登记任务，写操作自动挂时间线；完成/取消时收尾。状态只报能证明的，
不编造「思考中」。接口细节以 `docs/API.md` 为准，完整指南
`docs/AGENTS.md`。
