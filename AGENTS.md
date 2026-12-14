# FastMesh Agent 路由

先读与任务匹配的 skill，不要一次吞全部：

- 安装、连接、更新、卸载、连不上排查 → `skills/fastmesh-setup/SKILL.md`
- 看屏幕、点按钮、打字、窗口、被主人抢鼠标 → `skills/fastmesh-desktop/SKILL.md`
- 执行命令、读写文件、传文件、进程 → `skills/fastmesh-host-io/SKILL.md`

共同纪律：每个主人请求先 `protocol_task(action="start", title=...)`
登记任务（strict 准入下没登记的写操作会被执行前拒绝）；
读四维 result，HTTP 200 不等于成功；结果未确认先核对再
confirm/void，不盲重试；完成/取消时收尾。状态只报能证明的，
不编造「思考中」。接口细节以 `docs/API.md` 为准，完整指南
`docs/AGENTS.md`。

派活注入：父 Agent 先登记任务，把 task_id 传给子代理；子代理
以 parent_task_id 建子任务（带 claimed_actor_id 自报标识，
只作追溯不作授权），自己的写操作挂子任务，收尾完成子任务；
父任务在子任务未收尾/待核对时不能完成。423 是主人接管（等
恢复），409 GUI_BUSY 是别的任务占用（等+重新观察），都不要
重试循环。
