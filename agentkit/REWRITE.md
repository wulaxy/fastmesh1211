# 接入包重写说明（2026-12-18，不随包发出）

一份源 `SOURCE.md` 按 common/gui/shell/fs 分节，`render.py`
渲染四份：gui / gui-shell / gui-fs / full。repo 的 skills/
也由同一份源渲染（`--write-skills`），不再手写多份。

## 约束保留（旧文档 → 新位置）

- 设备绑定申请→主人面板批准、无密钥、pending 只有申请/查
  状态、被拒不反复申请、不冒充他人 id → common
- 403 查配置/能力没勾找主人不绕、身份校验 /agents/me → common
- snapshot 开工即探活、不连环 health、一条长连接、不紧循环
  重试、连不上查内网找主人唤醒 → common
- 写自动记 Operation、intent L1/L2、L3 面板批准绑精确参数、
  显式 Task 只用于子任务/长目标、错 task_id 拒不降级、
  HTTP 200≠成功、结果不明自己观察界面/文件不盲重试、错误 recovery、
  破坏性先问、改动恢复、set_intent 气泡 → common
- exchange 目录规矩、shared 标注、不动别人文件夹 → common；
  建目录动作 → shell/fs（gui 类无此通道）
- 元素优先、截图梯度 low/ROI→standard→high、observe 自动
  差量/since="" 全量、语义过滤只回候选、selector 直达/
  歧义回候选、act 回差量、expected_epoch、stale 重观察、
  不盲打字、act_sequence 守卫/失败停/不重放、wait_for
  长轮询 → gui
- intent 车道明细、copy_reply 读回复 → gui
- 409 GUI_BUSY 等待重观察、423 接管停手/恢复后重观察、
  锁定/UAC 停手、UIPI 提升窗口、关窗 WM_CLOSE/句柄复用
  守卫 → gui
- 虚拟剪贴板独立槽、借系统剪贴板恢复 → gui
- exec 无 shell 插值、request_id 安全重试、wait 内联/
  detached、输出头尾、批量一趟紧凑摘要、进程 kill 需
  pid+create_time、破坏性先问、SSH 计划任务唤醒 → shell
- file 读写/stat、expected_hash 防覆盖、原子写、大文件不
  并行走隧道/主人批准链接/电脑自下载 → fs
- MCP 模块集绑定时主人定、模型不自报 → START-HERE 生成段
  + install.py --tools + templates/mcp.json

## 明确舍弃及理由

- 官方/全量两版 + VARIANT.md 路由：被模块渲染取代，
  official 仅作 gui 导出别名兼容。
- desktop references/ 四份小文件：内容并入 gui 节，
  少一层跳转阅读。
- 包内 docs/AGENTS.md、agent-details.md、AGENTS.md、
  examples/、skills/ 三份：与 SKILL.md 重复，agent 读一份
  即可；full 包保留 docs/API.md 作接口细节按需读。
- 版本历史注记（0.10.38 等）、气泡显示名细节、timeline/
  stats 瘦身说明：不改变下一步动作。
- 子代理 parent_task_id 注入细节：common 只留显式 Task
  适用范围，细节在 docs/API.md（full）与 docs/AGENTS.md。
