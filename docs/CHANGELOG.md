# Changelog

## 0.11.26 - 2026-12-18

- 接入包整份重写：一份源 `agentkit/SOURCE.md` 按 common/gui/shell/fs 分节，脚本渲染 GUI / GUI+Shell / GUI+文件 / 全量四份，包内只含已授予模块的纪律（GUI 版文档+技能 3963B）；面板四个导出按钮，旧官方/全量两版与 VARIANT.md 退役（official 作 gui 别名兼容）。

- 省 token：snapshot 默认只带进行中任务（已完成历史改 include=progress 按需取），静态字段瘦身；observe 自动差量（SDK/MCP 自动带基线，变化≥80% 自适应全量），语义过滤（role/name_contains/visible/enabled）只回候选，元素瘦身；act/act_sequence 带基线时自动回差量，省一轮 observe。
- MCP 工具按模块裁剪：gui（observe/act/act_sequence/intent/wait_for）/shell（exec）/fs（file），FASTMESH1211_MCP_TOOLS 支持 gui、gui+shell、gui+fs 等组合，默认 core 不变；有官方工具+SSH 的 Agent 只拿 gui，不为别人的能力付 schema。
- 信箱与跨 Agent 委派删除：Agent 间消息走各自对话通道；CORE_TOOLS 8→7。错误带下一步：歧义回候选、不可调用/拒焦点/序列中途失败结构化 recovery。/protocol/stats 增加 observe_stats 计数。

## 0.11.24 - 2026-12-17

- 省额度：信箱巡查改 5 分钟脚本探活唤醒为主、定时心跳改每小时保底（`fastmesh-mailbox-hourly`，每 60 分钟）；核心 SKILL 瘦到约 3KB，细节挪到按需读的 `docs/agent-details.md` 并随接入包发出；截图元素优先、先 low/ROI 再 standard；多步确定性工作一个脚本一趟做完。两版接入包同步。

## 0.11.23 - 2026-12-17

- 信箱巡查统一规范：两版接入包都带 `MAILBOX-PATROL.md` 和模板——第一层脚本探活 `fastmesh-mailbox-probe` 每 5 分钟（模板 `templates/mailbox_probe.py`，只看 mailbox_unread，有未读打印唤醒行、否则静默），第二层定时心跳 `fastmesh-mailbox-10m` 每 10 分钟（模板 `templates/mailbox-heartbeat.txt` 原样作任务正文）。所有 Agent 同名同间隔同静默规则。


## 0.11.22 - 2026-12-17

- 时间线详情标签/值两列对齐；信箱删除加全选；接入教程瘦身，面板只留一句选版说明。
- 气泡文字按整个气泡居中；任务名自动推导（intent→任务标题→会话 intent→进行中任务→操作名），角色·任务始终显示。

## 0.11.21 - 2026-12-17

- 接入包分两版：官方工具版 `FastMesh-AgentKit-Official.zip`（平台已有官方设备工具，文件/窗口/剪贴板优先走官方，shell 与多 Agent 走 FastMesh）与全量版 `FastMesh-AgentKit-Full.zip`（无官方工具，全部走 FastMesh）。面板「接入 Agent」页两个按钮分别导出，交换文件夹放两份；每包带 VARIANT.md 写明版本与工具分工，manifest 标 variant，包内 SKILL.md 路由段按版本替换。

## 0.11.20 - 2026-12-16

- 气泡光晕与边框同色（应用状态），不再蓝泡红光晕；半透明保留。

## 0.11.19 - 2026-12-16

- 气泡改半透明：主体底色约一半透明，桌面透得过来、不挡视线；边框、圆点、文字保持实，文字加白色描边，忙乱桌面上仍可读。断边缺口不变。

## 0.11.18 - 2026-12-16

- 气泡精修（保留 A 版断边）：去主体渐变与圆点高光，平面纸色底；时长改等宽粗体、缺口标签加大并用白色描边保可读；主体谁粗体、任务常规字重；边框略细、阴影中性化、宽度收紧。

## 0.11.17 - 2026-12-16

- 面板与气泡视觉打磨（无功能变化）：面板分区改成安静的白面（细边框、极淡阴影），侧栏、标题、行 hover、状态丸（柔和底色，正常为绿）、分段筛选（凹槽轨道+浮起的选中项）、统一焦点环、空状态虚线框、滚动条一并精修，控件仍是同一套 32px 盒子、行距仍紧凑。气泡保留断边缺口（时长/操作骑线、主体谁 · 任务、圆点看任务、边框看应用），只做质感：6 倍超采样抗锯齿、主体微渐变、底部柔和投影、圆点同色光圈、缺口标签双层光晕、内边距放宽。

## 0.11.16 - 2026-12-16

- 气泡「破开」按 UI 库的 notched outline / readout pill 重做：边框线在上边正中断开、运行时长骑在断口线上，下边同样断开、当前操作骑在线上，不再是往里凹的槽。圆点看任务、边框看应用的双通道颜色不变。

## 0.11.15 - 2026-12-16

- 顶部气泡改版：不再是胶囊，主体只写谁 · 任务，上边凹口放运行时长、下边凹口放当前操作；左边圆点看任务状态（绿运行、蓝等待、红受阻/待核对、灰过期），边框和底色看应用状态（蓝正常、绿已恢复、红已暂停/锁定），两个通道不混用；面板设置里有图例。空闲隐藏、过期与停滞传输隐藏规则不变。

## 0.11.14 - 2026-12-16

- 顶部气泡写上任务：谁负责 · 任务短名 · 状态 · 运行时长（如「Muse · 面板优化 · 子代理 · 12:34」），方便分辨在干哪件事；任务名只取短标签，路径、链接、密钥类内容不进气泡。

## 0.11.13 - 2026-12-16

- 文件传输 2 分钟无进度不再挂气泡：停滞的上传/下载不再显示为正在操作文件，有新进度时恢复显示。

## 0.11.12 - 2026-12-16

- 面板控件统一成一套：按钮、下拉、输入框、分段筛选同高同圆角同边框同字号，强调只靠填充色；时间线工具栏分两行（状态筛选与 Agent/类型筛选一行，选择与清理动作一行）；各页行距收紧、列对齐，时间线行内带类型与耗时，信箱操作移到行首。

## 0.11.11 - 2026-12-16

- 面板样式统一：蓝白设计令牌（色彩/字阶/间距/圆角两档），状态色只留蓝、橙、红、灰，去多余阴影，分区标题层级拉开。

## 0.11.10 - 2026-12-16

- 时间线可按 Agent、操作类型筛选，和状态筛选（全部/失败/待核对/待批准）组合使用。
- 详细设置可导入 Agent 的 SSH 公钥（粘贴、校验、确认后写入 administrators_authorized_keys），可查看和移除已导入的钥匙；只在面板操作。
- 接入包信箱巡查：每 10 分钟定时任务 + 每 5 分钟轻量脚本探活，两层一起设。

## 0.11.9 - 2026-12-16

- Panel: pending device approval shows 新建 Agent and 绑定已有 Agent as two equal options, no hidden create fold.

## 0.11.8 - 2026-12-16

- AgentKit: each agent creates its own exchange space mirroring the PC structure, keeps kit/skills there, updates from PC exchange.

## 0.11.7 - 2026-12-16

- 信箱巡查写进接入包与技能：每 10 分钟定时任务查信箱；离线/无未读静默，
  读了打已读、该回就回，任务做完顺手查一次。

## 0.11.6 - 2026-12-16

- 待核对文案写明：需要你核对什么、请看什么现状、看完点确认生效还是作废（概览和时间线）。

## 0.11.5 - 2026-12-16

- 公开文档与面板只署名 wulaxy、Muse Spark。

## 0.11.4 - 2026-12-16

- 关于页作者改为 wulaxy、Muse Spark。

## 0.11.3 - 2026-12-16

- 面板删除补齐：时间线可勾选删选中/全选/清空全部（按时间删保留为
  选项）；信箱列表只显示预览、点开看详情，可删单条/选中；监听最近
  事件可删单条/清空；日志可清空。删除都只在面板里，Agent 调不了，
  进行中和待核对的时间线记录仍保留。
- 关于页补上项目和家里几位的介绍。

## 0.11.2 - 2026-12-16

- 安装目录只留几个文件夹：运行数据（配置/身份/信箱/日志/任务/
  钩子）全部进 `data\`，旧位置首次启动自动迁移；`exchange\`
  留在根目录，说明文件进 `docs\`、图标进 `assets\`、任务脚本
  进 `scripts\`。根目录只剩 exe、卸载程序和这几个文件夹。

## 0.11.1 - 2026-12-16

- 源码根目录只留几个文件夹：散文件归入 docs/scripts/skills，
  根目录只剩 README/pyproject/LICENSE/AGENTS/.gitignore。

## 0.11.0 - 2026-12-16

- 概览待核对逐条说清：谁、做了什么、目标、时间、为什么不确定，
  确认/作废后果写明；操作记录从此存目标（命令/文件/窗口，敏感打码，
  输入文字只记字数）。
- 信箱：Enter 换行、Shift+Enter 发送，默认发给全部。
- 监听：最近事件置顶自动更新、删刷新按钮；Codex 通知改链式转发，
  和 Codex 自己的 computer-use 通知一起工作，不再报冲突。
- 时间线筛选拆成全部/失败/待核对/待批准，可按时间删除旧记录
  （进行中和待核对不删，仅面板能删）。
- 「关于」独立成页；「Agent 与接入」改名「接入 Agent」，
  「身份卡」改名「详细设置」并重做外观（开关行对齐、细分割线分组）；
  侧栏标题下显示版本号。

## 0.10.59 - 2026-12-16

- 面板留言页按聊天逻辑重排：工具栏钉顶（全部/未读、搜索、导出、刷新）、
  消息独立滚动旧→新、打开停在最新、输入框钉底随时能发，Enter 发送；
  每条可直接回复。时间线筛选栏吸顶、日志区撑满窗口、
  Agent 页接入入口上移，不再滚到底才能操作。

## 0.10.58 - 2026-12-16

- 托盘看门狗：服务静默挂死自动复活，崩溃原因写日志。

## 0.10.57 - 2026-12-16

- 已绑定设备重新申请带新名更新面板显示名；接入包 manifest
  导出时动态取服务版本不再滞后。

## 0.10.56 - 2026-12-16

- 历史身份旧任务闲置超 1 小时系统自动归档关闭，不再谁都关不掉；
  面板时间线「未收尾」可由主人关闭任何任务（待核对须先处理）。

## 0.10.55 - 2026-12-15

- 过期状态超过 1 小时不再显示在气泡/面板活动里，旧历史任务不挂屏。

## 0.10.54 - 2026-12-15

- 面板删手动添加 Agent：只留内网设备主动申请、主人批准（选已有身份或批准时新建）。

## 0.10.53 - 2026-12-15

- 面板全页审美与文案：删功能说明段，短标签；统一留白与
  分割线；Agent 行不再显示剪贴板内容预览；时间线结果
  说人话；设置只留开关名；关于页删架构说明。

## 0.10.52 - 2026-12-15

- 面板 Agent 页去重：删顶部已绑定设备列表，绑定状态与解除绑定只在已登记 Agent 行显示；待批准/已拒绝申请仍在申请区。

## 0.10.51 - 2026-12-15

- 精简第二轮：删离线生成文件 docs/openapi.json（5329 行）
  与重复工具表 examples/openai_tools.json（1203 行）及
  生成脚本；接口一致性改由测试直接校验 docs/API.md
  与实际路由。监听适配器、意图车道、事件总线、
  自动更新保留。

## 0.10.50 - 2026-12-15

- 项目精简：删已废弃兼容层——信箱 inbox/list/ack/resolve
  端点与 SDK/MCP 动作（日常只 send/receive）、
  /protocol/admission、任务级 reconcile（只留 Operation 级）、
  PATCH 任务更新（只留 POST update）、activity_note 字段、
  admission_mode 配置、MUSE_AGENT_* 旧环境变量与旧数据目录、
  仍用已删 Token 的集成测试。核心不变：设备绑定、
  observe/act/sequence、信箱、气泡、面板。

## 0.10.49 - 2026-12-15

- 气泡三层定版：谁负责 · 最重要的一件事 · 运行时长数字
  （如「Muse · 子代理 · 12:34」，不写「运行中」），每秒跳动。
  优先级：操作桌面 > 等你/L3 批准 > 异常/待核对 > 子代理
  （多个写数量）> 普通活动 > 状态过期（灰）；蓝正常、橙等你、
  红异常、灰过期，空闲隐藏。任务名/intent/多久前/需要桌面/
  标记全下气泡，面板保留细节。接管点击/悬停行为不变。

## 0.10.48 - 2026-12-15

- 子代理标识：子任务（parent_task_id 或 claimed_actor_id）
  下的操作在气泡、面板概览/Agent 页、时间线统一显示
  「子代理操作中」+ Agent 名 + 活动；主代理操作不带标识。
  derived activity 与 timeline 行带 is_subagent/actor_label。
- 长操作进度：GET /progress 一趟看运行中 exec 的耗时、
  最后活动、输出尾巴、60 秒无输出标 stuck_suspected；
  snapshot 搭载 progress；exec 输出实时落盘不再等退出。
- POST /exec 接受 command 字符串别名，少一趟 422。

## 0.10.47 - 2026-12-15

- Token 功能彻底移除：设备绑定（主人面板批准）成为唯一
  认证，未知/待批准设备只能申请绑定和查状态，其余全部
  拒绝（/health 也不例外）。删 X-FastMesh-Token 鉴权、旧
  共用 Token、签发/复制/重置/DPAPI 保管、面板 Token UI、
  config 的 token 字段、SDK/MCP/CLI 的 Token 参数与环境
  变量、事件摄入的独立凭据（改仅本机来源）。已有身份、
  能力与设备绑定原样保留，agents.json/config.json 里的
  旧凭据字段迁移时自动剥除；历史任务仍显示在 legacy
  历史身份下。破坏性变更：旧客户端带 Token 参数会直接
  报错，请升级客户端并走设备绑定。

## 0.10.46 - 2026-12-15

- 设备绑定免 Token：内网设备（Tailscale 节点）POST
  /device/register 申请绑定，主人在面板「Agent 与接入」页
  批准（绑定到现有 Agent，或新建身份勾能力）/拒绝（24 小时
  冷却）/解除绑定；批准后该来源 IP 不用 Token 直接以该
  Agent 身份连接，身份卡能力/L3/租约/Operation 规则与
  Token 完全一致，auth_method=device。未知设备只有申请
  权限（限流+待批准上限+7 天过期），公网来源永不接受，
  不自动绑定任何已有 Agent；Token 鉴权不变，旧 Token
  仍按原计划等确认后吊销。概览「需要你处理」与导航徽标
  显示待批准申请；绑定/拒绝/解除进审计。客户端
  register_device()/device_status()，Token 可空。

## 0.10.45 - 2026-12-15

- 效率第二批：元素差量 `observe?since=<snapshot_id>` 基线
  连续（同 Agent/窗口/参数、未截断）才回 delta
  （upserts+removed_keys），否则全量+reset 标记，合并与
  全量快照逐项一致；受限序列 `POST /act/sequence`
  同构 act 步（≤20 步、总等待≤30s、无循环分支表达式），
  depends_on_ui 步要求前步 after 白名单守卫，失败即停回
  completed/stopped_at/reason/state，每步查能力/租约并记
  Operation，request_id 去重整条不重放；MCP 核心收敛
  动词 observe/act/act_sequence/intent/wait_for/exec/file/
  mail（19→8 工具，描述 6114→2092 字节），exec 与 GUI
  不合并。顺修 /act 此前绕过 Operation 与能力准入。

## 0.10.44 - 2026-12-15

- 效率第一批五项：统一 state envelope（snapshot_id/
  state_version/window/elements/status）+ `GET /observe`
  一趟观察，截图默认不带（low/standard/high 按需）；
  `POST /act` 动作回同一 envelope，executed/effect 分开，
  after 白名单谓词 visible/focused/text_contains（限定
  范围）+ wait_ms 本地等待替代轮询；观察绑定
  element_ref，过期 STALE_ELEMENT 明确失败、不自动刷新
  不用旧坐标，SDK 透明传 epoch；截图 low 档 640/q50 +
  roi 区域裁剪；结构化错误全带 code/retryable/
  reobserve_required/recovery，恢复建议不绕授权。
  旧接口兼容保留。

## 0.10.43 - 2026-12-15

- 每 Agent 独立虚拟剪贴板：服务端文本槽，各读/写/清自己的，
  不碰主人系统剪贴板、互不打架。`GET/POST/DELETE
  /clipboard/virtual`，`POST /clipboard/virtual/paste` 临时借
  系统剪贴板粘贴后恢复主人内容。持久化、128k 字上限、
  clipboard 能力门禁（paste 还需 desktop_gui）。copy_reply
  捕获后存入自己的虚拟槽并恢复主人剪贴板。面板 Agent 行
  显示打码预览与字数、可清空，全文不进面板。SDK/MCP/skills
  同步，优先用虚拟剪贴板。

## 0.10.42 - 2026-12-15

- 信箱最小集（设计 §17）：日常只剩 send/receive 两动作。
  `POST /mailbox/receive {ack_ids?}` 下次收信确认上一批已读
  （只认自己收到的，未知 id 跳过）并一趟返回当前收件箱；
  收信本身不标已读，拉取后崩溃不会假已读。`type` 默认
  note、`task_id` 可选，不填不罚。旧 ack 端点保留兼容并标
  deprecated。SDK/MCP/skills/文档同步两动作说法。
- 面板信箱：全部/只看未读筛选、条数与未读数、最新在上；
  新增「导出 md 快照」：主人主动触发、保存对话框选位置
  （默认桌面），文件头标导出时间与非权威，沿用密钥打码，
  改文件不影响信箱状态。服务端仍是唯一权威，不做文件存储。

## 0.10.41 - 2026-12-15

- Token 复制与重置分离：每行「复制 Token」复制当前那份、「重置 Token」
  换新且旧的立即失效（确认框说明，新 Token 自动复制且可选中）。
  新发/重置的 Token 用 Windows DPAPI（当前用户）加密保管在本机，
  鉴权仍比哈希；只有面板能复制，没有 HTTP 接口返回 Token。
  旧版发的 Token 没有加密副本，面板明说「先重置一次，之后可复制」；
  旧共用 Token 同样支持复制/重置，明文残留首次复制时自动转加密保管。
- 面板人话重设计：导航 9→7（Agent 与接入合并、关于并入设置），
  时间线/信箱带待办徽标，图标去重；概览一屏看服务、需要你处理
  （待批准/待核对/未读，可直接处理）、谁在做什么、最近事件
  （事件人话化，不再显示原始类型和完整路径）；接入改三步向导
  （建身份→勾能力→导出包+发 Token）；时间线「谁·做了什么·结果」
  +详情展开+全部/失败与待核对/待批准筛选，截图折叠，统计只报
  需要处理的；Agent 行瘦身两行、表单带标签，吊销/删除进红色
  危险区；设置开关即时保存、网络设置单保存按钮；信箱状态全中文；
  日志改蓝白同风格；监听事件去重。蓝白细分割线，少卡片。

## 0.10.40 - 2026-12-15

- 面板 Token 复制说人话：现有 Token 只存哈希、原文不可复制，Agent 页按钮改为「发新 Token 并复制」（先确认旧的失效），新 Token 自动复制且可选中手动复制；旧 Token 复制按钮禁用时说明原因。

## 0.10.39 - 2026-12-15

- 效率五项（设计 §16）：截图双档（标准默认 960 宽 q60，
  `detail=high` 全分辨率 q85，显式 max_width/quality 优先，
  裁剪不变，snapshot 内嵌同档）；timeline 默认摘要行
  （约 4–6KB/20 条，`detail=1` 全量，sessions 去
  operation_ids，stats 瘦身 totals+紧凑 per-agent，面板直读
  store 仍全量）；snapshot 按需（瘦身默认，
  `include=system_detail/capabilities/monitors`、`events=N`
  按需，紧凑 capabilities，gzip 阈值 512B 且移至最外层
  保证协议注入不丢，图片不重复 gzip）；减少串行往返
  （snapshot 成功即探活、`client.observe()` 一趟观察、
  信箱未读搭载 snapshot 字段+响应头、MCP 描述引导一趟）；
  技能文档压缩（根 SKILL 12.5KB→约 5.5KB，细节移
  docs/agent-details.md，禁区/恢复/takeover/L3/token 保留）。
- 四维 result 默认瘦身 {status, verification_category,
  needs_reconciliation, operation_id}，内部证据保留，
  `?detail=1`/`X-FastMesh-Detail: full` 取全；activity_note
  废弃（端点兼容+deprecated 标记，SDK/MCP/文档默认流程
  移除，活动服务端推导）；intent 能力查询移出默认流程
  （snapshot 紧凑 capabilities 已列车道）。

## 0.10.38 - 2026-12-15

- 协议仪式削减三阶段（设计 §15，主人批准）：Operation 一等化——
  每个受控写操作执行前服务端自动建 Operation（落盘失败拒绝
  执行），不再自动建临时任务；Task 可选化（委派/长目标/主人
  看进度才显式建），带错 task_id 404/403/409 拒绝、绝不降级
  为无任务操作；428 不再表示缺登记，准入改身份+身份卡能力，
  strict/audit 配置只作兼容保留。验证拆操作成功与目标成功，
  四态加「成功但验证不足」独立类，默认验证模板服务端自动跑
  （文件哈希回读/退出码/进程消失/剪贴板哈希等）；未知结果进
  Operation 层待核对，只拦该操作重放、不冻结其他工作；空闲
  只标 stale、永不自动完成。GUI 租约改绑 actor+instance（不绑
  任务，完成任务不释放，显式任务无续租特权），409 带持有者
  实例与最近活动。
- SDK/MCP/skills/文档去仪式：普通写直接做，可选 intent 一句话
  上气泡（不带不罚），MCP 核心工具去掉 protocol_task，新增
  operations/derived_activity/set_intent/reconcile 工具。
- 主人可见性：气泡/面板显示 Agent 名+推导活动（正在执行/最近
  执行/等待核对/状态陈旧）+可选 intent；session 自动分组只作
  展示检索，明确不是任务。向后兼容：显式任务、跨 Agent 委派、
  L3 面板批准、GUI fencing、身份卡能力、信箱四词、
  requires_gui、instance_id 全部保留；旧共用 Token 不动。

## 0.10.37 - 2026-12-15

- Anti-conflict minimal set (design §14.1): GUI lease fencing
  (`lease_epoch` on holder change; queued old-holder writes and
  mid-sequence input rejected server-side 409 with holder facts;
  lease release bumps control epoch; renewal only from real GUI
  writes, never heartbeat/read), SDK auto `instance_id`
  (timeline/stats log only, not authorization), mailbox
  four-word reply convention （收到/接受/完成/卡住， docs/skills
  only, no state machine), `requires_gui` task intent
  declaration (panel/bubble display, no reservation).

## 0.10.36 - 2026-12-15

- AgentKit 技能包与 Token 分离：面板导出永远不含 Token 和
  连接配置（删掉「包含连接配置」选项与旧明文 Token 写入
  路径），包内只有 skills/文档/安装脚本，可公开转发。
  Token 由主人在面板按 Agent 身份单独创建、勾能力范围，
  单独递给对应 Agent（CONNECT.md 写明流程）。旧 Token 与
  各 Agent Token 不受影响。

## 0.10.35 - 2026-12-15

- 信箱：Agent 之间存转发留言（定向/owner/all，类型
  note/request/handover/blocked/done，可挂任务，4KB 上限），
  已读 ack、发件人/主人 resolve，30 条/分钟限速，疑似密钥
  正文打码后才存。只报「已存入」，不假装推送/已通知；主人
  面板「信箱」页全可见、可发可解决，没有私聊。同伴消息
  不是主人授权，L3 仍只在面板批准。
- 跨 Agent 委派：父任务归属者把子任务 offer 给另一个
  Agent，子任务归承接者、offered 待接受（接受前不可写），
  拒绝附理由并回信；父任务等子任务收尾。深度限 3、祖先链
  防循环、没勾桌面 GUI 的不能接 GUI 活。
- 身份卡：面板改显示名（气泡/时间线/信箱实时显示新名字，
  气泡明确是谁在操作）、能力勾选（桌面 GUI/执行命令/读
  文件/写文件/剪贴板/意图 L1/L2/请求 L3/Agent 管理）服务
  端执行前拦截，没勾 403；可选到期与 IP 绑定。operate
  默认全开、readonly 默认读文件+L1，现有行为不变；身份卡
  只能主人在面板改，没有 HTTP 接口。旧 Token 继续可用，
  未吊销。
- SDK/MCP/skills/AgentKit/文档同步：mailbox/delegate 工具与
  客户端方法。

## 0.10.34 - 2026-12-15

- 多 Agent MVP：一个 Agent 一份 Token（`fm_<agent-id>_…`），
  服务端只存哈希，面板「Agent」页创建/轮换/吊销、看档位
  （operate/readonly）、上次请求、当前任务与租约。身份靠
  Token 证明，`FASTMESH1211_AGENT_ID` 配错直接 403；自报
  `claimed_actor_id` 冒充别的已登记 Agent 会被标记。
- 任务归属：任务归创建者所有，别的 Agent 只能读，写操作
  执行前 403 `TASK_NOT_OWNED`。GUI 租约仲裁：同一时刻只有
  一个 Agent 能动桌面，抢不到 409 `GUI_BUSY` 带持有者名字
  与任务；空闲 5 分钟自动释放，主人接管（423）收回租约，
  面板可强制释放。气泡显示是谁在操作；统计按 Agent 分桶
  （服务端派生，不评分），共用 Token 时期归 legacy 桶。
- 旧共用 Token 双接受迁移：身份记为 legacy（未验证），可
  迁为哈希存储去掉明文；面板可吊销，吊销后旧 Token 401
  且不自动生成新明文。readonly 档位写操作与 L3 请求在
  服务端拒绝；L3 确认绑定 Agent+任务+参数哈希。
- SDK/MCP/CLI/skills/AgentKit 同步：`FASTMESH1211_AGENT_ID`、
  `agent_me`/`agents`/`gui_lease`/`release_gui_lease`、
  CONNECT.md。信箱与跨 Agent 委派是下一批（见
  docs/multi-agent-design.md）。

## 0.10.33 - 2026-12-15

- 修复面板「复制 Token」必失败：面板私有的剪贴板代码没声明
  ctypes 指针类型，64 位句柄被截断、GlobalLock 返回空，而且
  先清空剪贴板再失败——复制没成，原剪贴板还被清掉。面板改走
  共享 clipboard 模块（声明类型、占用重试、回读验证后才报
  成功），不再有第二份实现。
- 剪贴板写入全程带成功/失败返回值：clipboard 粘贴打字在回读
  验证通过前绝不 Ctrl+V（否则会把主人之前复制的内容粘进目标
  窗口）；copy_reply 复制出非文本/空内容时也恢复原剪贴板，
  恢复失败如实报，不假装已恢复。
- sequence/key 组合键带硬件扫描码（MapVirtualKey），只认扫描码
  的应用也能收到 Ctrl+C/Ctrl+V。

## 0.10.32 - 2026-12-15

- 意图车道：规范化让电脑用代码替 Agent 干确定性活，不再让
  小操作走全流程。服务端按能力注册表+上下文分级，Agent
  不能自降级；未知意图默认拒绝。
- L1 小操作免登记仪式（open_app_and_wait 按应用名开已装
  应用并本地等窗口、focus_window、wait_for、
  observe_readonly）：显式任务管理、隐式操作登记——每次
  自动记 Operation 执行记录，带自动验证与结构化 diff。
  通用 click/type 永远不是 L1（点击含义看上下文）。
  L1 开应用不带参数、不收任意路径，防 exec 绕过准入。
- L2 受限写入（需登记任务）：fill_form 按可访问名/
  automation_id 填字段、读回验证、歧义停、永不提交；
  copy_reply 点复制按钮拿全文，剪贴板序列号守卫——复制后
  剪贴板被改过就拒绝覆盖恢复；activate_element 语义
  激活命名元素。
- L3 高风险闭环：submit/pay/delete/send 等语义（参数或
  解析出的元素/字段名）升级，确认绑定精确参数哈希、过期、
  单次使用；Agent 建确认请求，主人只在本地面板时间线
  批准/拒绝——没有 HTTP 批准接口，Token 持有者不能自批。
  参数变了必须重新确认。
- SDK/MCP/skills/AgentKit 同步：小操作优先 intent 工具；
  能力注册表随服务版本走（GET /intent/capabilities）。

## 0.10.31 - 2026-12-15

- SDK 自动注入：Python 客户端自动带任务标识、自动生成
  request_id；task_scope/subtask 上下文管理器登记/收尾，
  异常不假装完成。MCP 走同一客户端。
- 子任务树与委派元数据：parent_task_id 建子任务，
  claimed_actor_id 自报追溯与服务端 auth_principal 分开；
  父任务在子任务未收尾时不能完成；面板时间线缩进子任务。
- 冲突提示：423 主人接管与 409 别的任务占用明确区分，
  带 holder/do_not_retry/等待指引/epoch。
- 可信统计：/protocol/stats 服务端派生计数（未登记被拒/
  失败/未确认/每任务截图数），不收 Agent 自报、不评分；
  面板时间线顶部摘要。

## 0.10.30 - 2026-12-15

- 服务端强制准入：strict 模式下没登记有效任务的写操作在执行前
  被拒绝（428 TASK_NOT_REGISTERED，附登记方法）；audit 模式只记
  would_reject 并建临时任务（存量安装默认，面板可切换，将来大
  版本移除）。新装默认 strict。只读、截图、等待、协议任务管理、
  钩子事件摄入豁免。无紧急旁路：Token 持有者也要登记任务。
- 四维结果：transport/execution/verification/task 分开记，
  HTTP 200 不再推导成功——exec 非零退出记 execution failed，
  门禁拒绝记 rejected。
- 幂等扩展到 click/type/text-write（request_id，24 小时窗口，
  同 id 不同载荷 409）。
- 待核对生命周期：结果未确认/效果不符/未知/中断进入
  needs_reconciliation，气泡优先显示「结果未确认」，核对
  confirm/void 前任务不能完成；面板时间线可直接核对。

## 0.10.29 - 2026-12-14

- 操作协议地基：Task/Execution/Evidence 三对象与协作时间线
  （`/protocol/tasks`、`/timeline`）。无 Session 无心跳；写操作
  带 `X-FastMesh-Task` 挂任务，没带自动建「未登记操作」临时
  任务；超时变 stale 不证明离线；重启后进行中执行标 unknown。
- 面板新增时间线页；气泡显示「任务标题 · 状态短语 · 最后更新
  时长」，只报能证明的状态，不编造思考中/卡住。
- 效果验证：GUI/launch/type/元素点击可带 `verify` 后置条件，
  本地轮询返回 evidence（confirmed/not_confirmed/violated/
  unknown/not_requested）；launch/type/toggle/文本写有服务端
  默认验证模板，普通点击不宣称效果。
- 基础操作补齐：文本读写（UTF-8、1MB、expected_hash 防覆盖、
  原子写）、窗口动作（聚焦/最小化/最大化/恢复）、关窗口、
  进程列表/结束（pid+创建时间校验，不按名杀）。
- MCP 新增 protocol_task/timeline/text_read/text_write/
  window_action（核心）与 window_close/processes/process_kill
  （高级），核心组按 schema 预算约 6.5KB；skills 拆三份
  （setup/desktop/host-io）+ AGENTS.md 路由；AgentKit 带
  START-HERE 与合并式安装脚本，Token 不进包。

## 0.10.28 - 2026-12-14

- 小响应多一趟往返定位并修复：实测小响应首字节约 325ms、完整
  约 660ms，响应超过约 1.7KB 则一趟约 322ms，gzip 压小反而变慢
  ——根因是 uvicorn 把响应头/正文分开写、小段被 Nagle 扣住等
  ACK。服务协议现在对每个连接设 TCP_NODELAY，正文紧跟响应头
  同一趟发出。
- 快照组合：`GET /snapshot?include=elements,screenshot` 一次拿
  截图+窗口+前台元素树+epoch，默认仍精简；响应新增
  `desktop_state`（原 `GET /gui/state` 已删除并入）和
  `capabilities` 功能标记。
- 执行生命周期：`sequence`/`launch` 支持 `request_id` 幂等
  （同 id 同请求返回原结果不重跑，不同请求 409；状态
  done/interrupted/failed/unknown 诚实报告，服务中途重启的
  操作标 unknown 不假装成功，记录落盘保留 500 条）。GUI 操作
  全局串行调度，并发请求排队、超时 `409 GUI_BUSY`，不再交错。
  序列/打字后释放残留修饰键；focus/元素操作支持
  `expected_pid`/`expected_process` 防 HWND 回收复用
  （`409 HWND_REUSED`）。顺带修 drag 缺 `expected_epoch` 字段。
- MCP 工具分组：默认只暴露约 13 个核心工具（观察/操作闭环，
  单步 click/type/key 保留），高级工具不进默认列表省上下文，
  `FASTMESH1211_MCP_TOOLS=all` 全开。
- 条件等待：`POST /wait` 服务端长轮询窗口出现/消失、元素存在、
  软件事件、接管状态变化，代替 Agent 反复轮询。事件查询新增
  `cursor_invalid`，游标失效（被挤出/指向未来）可识别、提示
  重新同步，不再静默丢事件。
- 冗余清理：删除 multipart `POST /files/upload`（upload-raw /
  upload-archive / 分片续传保留）和 `GET /gui/state`（并入
  snapshot），客户端 `state()` 改走 snapshot；文档以 API.md 为
  单一事实源，其余文档链接引用不再重复维护接口细节。

## 0.10.27 - 2026-12-14

- 减少往返次数（隧道单请求实测 0.33–0.66 秒，新建连接再多约
  0.5 秒握手）：新增 `GET /snapshot`，系统摘要、窗口列表、接管
  状态（含 epoch）、前台窗口、最近软件事件一次返回，可选内嵌
  小截图；桌面操作响应附带轻量 `state`（控制状态/epoch/前台
  窗口/光标），不用再查一遍。响应带 `Server-Timing` /
  `X-FastMesh-Processing-Ms` 头，方便拆网络与处理耗时。
- 命令幂等与流续传：`/exec`、`/exec/stream` 可带 `request_id`，
  同 id 同请求返回原任务不重复执行，同 id 不同请求 409；
  `wait_seconds` 让快命令一次往返拿到结果，`GET /tasks/{id}?wait=`
  长轮询代替反复查。流式输出带序号 `seq` 并落盘，带
  `request_id` 时断线不杀命令，用 `after_seq` 重连或
  `GET /tasks/{id}/events` 续传，不丢行不重复；不带
  `request_id` 仍是断开即杀。
- 批量输入：`POST /gui/sequence` 一次提交有序
  move/click/drag/scroll/key/type/wait，全部先校验（有错一个
  都不执行），本地顺序执行并逐项汇报；用户接管立即中止剩余
  操作并报告停在哪一步。气泡只显示一次接管。
- 接管 epoch：用户接管和恢复各让 epoch +1，`control-state`、
  `wait-resume`、423 响应和 `X-FastMesh-Control-Epoch` 头都带
  当前 epoch。GUI 操作可带 `expected_epoch`（请求体或
  `X-FastMesh-Expected-Epoch` 头），过期返回 409
  `STALE_EPOCH` 并提示重新确认界面，不带 epoch 的旧请求照常。

## 0.10.26 - 2026-12-13

- 面板界面收拾：拆掉卡片套卡片，改细分割线列表，层级靠字号、
  灰度和留白；状态字号降到 18px，辅助文字加深到合格对比度，
  版本号只在概览出现一次，PID 改纯文字，禁用按钮一眼能看出
  禁用。导航焦点框换蓝色细环（键盘可见），开关键盘焦点可见，
  禁用开关斜纹底 + 状态文字说明原因（未检测到/冲突/暂不支持），
  监听地址输入框边框修复（原 CSS 变量未定义，框没画出来）。
  概览下半屏加「最近事件」，设置按通用/气泡与接管/安全分组。
- 更新入口：打开面板时自动查 GitHub 最新 Release（6 小时缓存、
  失败安静，设置可关），有新版在概览顶部细横幅提示，可下载
  并安装、跳过此版本或关闭；关于页和概览版本号旁可手动检查。
  只认本仓库的安装包，下载后校验 SHA-256 才启动安装程序，
  不静默安装。
- 命令执行不再弹窗抢焦点：`/exec` 与 `/exec/stream` 启动子进程
  时加 `CREATE_NO_WINDOW` 并隐藏窗口，控制台程序在后台跑，
  不再弹出终端窗口抢鼠标键盘（detached 的 GUI 程序不受影响）。

## 0.10.25 - 2026-12-13

- Agent 申请恢复：用户接管暂停后，Agent 可调用
  `POST /gui/request-resume` 申请继续，电脑上弹一个普通窗口
  （不排除屏幕捕获，UU 等远程桌面里能看见、能点）让他点
  「允许继续 / 暂不允许」；气泡本身仍不进截图。一次只能挂
  一个申请，拒绝冷却 5 分钟、关闭/Esc/120 秒超时冷却 1 分钟，
  冷却中不弹窗。`control-state` 增加 `resume_request` 状态，
  `wait-resume` 被拒绝时提前唤醒并返回 `outcome`。面板设置
  新增「允许 Agent 申请恢复」开关（默认开）。MCP 新增
  `request_resume` 工具。

## 0.10.24 - 2026-12-13

- Smoothness/performance round 2, all measured on the target PC.
  `/system` 541ms -> ~5ms: CPU sampling no longer blocks 200ms
  (non-blocking sampler, primed at startup) and top processes come
  from one NtQuerySystemInformation call (~2ms) instead of psutil
  opening ~250 processes individually (~350ms), psutil fallback
  kept. `/events/wait` wakes on ingest via a condition variable
  (~1ms) instead of 250ms polling (~200ms measured). First click
  on the panel 监听 page no longer imports the FastAPI stack into
  the GUI process (~0.4s stall): adapters/events routers are built
  lazily in the service only. Audit/allowlist middleware is pure
  ASGI instead of BaseHTTPMiddleware (per-request task + body
  buffering). GUI/service startup drops urllib.request (~80ms),
  secrets and ipaddress from eager imports; health probe is a raw
  socket, pid checks use ctypes (psutil no longer enters the GUI
  process). Panel refresh reuses the poll thread's status instead
  of a second probe; start/stop feedback polls at 0.1s. Service
  idle thread wakes 1s (0.5s while locked), control-state
  heartbeat 4s. Bubble pill/halo renders are cached (dot blink no
  longer re-renders + blurs every 0.45s). PNG screenshots use
  compress_level 3 (lossless, ~16ms faster encode). Log/event
  tails seek instead of reading whole files; file listing uses
  scandir's cached stat.

## 0.10.23 - 2026-12-13

- Removed the screen-edge ring. A full-screen layered window forced
  DWM to composite the whole desktop on every breathing frame
  (measured ~10% of a core in dwm.exe at 1920x1080); partial/local
  refresh does not help on a fixed-refresh LCD. The takeover glow
  is now a halo around the top bubble itself (blue breathing while
  the Agent drives mouse/keyboard, steady amber while the user has
  taken over, short red on failure) — the badge canvas is ~1% of
  the ring's pixels per frame. Halo padding is click-through
  (WM_NCHITTEST); the pill stays clickable only in the lock state.
- Overlay loop is event-driven (MsgWaitForMultipleObjectsEx + wake
  messages on activity/settings changes) instead of polling: idle
  bubble wakes once per 30s topmost check, dot blink and display
  holds wake on their own timers, breathing still ~60fps.

## 0.10.22 - 2026-12-13

- Smoothness pass. Packaging switched from PyInstaller onefile to
  onedir (`FastMesh.exe` + `_internal/`): onefile re-extracted
  ~40MB to %TEMP% on every launch (~2s even for `--version`), so
  startup, tray wake-up and service spawn all stalled. The Inno
  Setup installer ships the folder; upgrading over a onefile
  install keeps the same exe path, config and token.
- Tray clicks and double-click wake-up now respond in ~0.15s
  instead of up to 2s (poll loop split: fast event cadence, slow
  status probe). Titlebar icon/DWM styling runs once instead of
  every poll (also stops leaking GDI handles).
- Panel refresh no longer spawns `schtasks` every 5s (autostart
  cached 60s), config re-read only on mtime change, health probe
  timeout shortened, DOM updates diffed, log rendering capped at
  the last 300 rows.
- Overlay loop is adaptive (~60fps only while breathing/flashing,
  20fps idle) instead of a flat 100fps; mouse-move hook events are
  throttled before the takeover check.

## 0.10.21 - 2026-12-13

- Four more hook adapters: WorkBuddy (`~/.workbuddy/settings.json`
  Stop + Notification; fully quit and reopen WorkBuddy after
  toggling), MiniMax Code (local plugin package under
  `~/.minimax/plugins/`, Stop + PermissionRequest), and OpenCode
  (global plugin file in `~/.config/opencode/plugins/`,
  `session.idle` / `session.error`). Events:
  `workbuddy.task_stop` / `workbuddy.notification`,
  `minimax.task_stop` / `minimax.notification`,
  `opencode.session_idle` / `opencode.session_error`.
- 豆包 (Doubao) is listed as detected-but-unsupported: it has no
  local hook mechanism, so the panel switch is disabled with the
  reason instead of pretending to listen.

## 0.10.20 - 2026-12-13

- Three more hook adapters on the event bus: Claude Code
  (`~/.claude/settings.json` Stop + Notification, merged without
  touching other settings), Codex (top-level `notify` in
  `~/.codex/config.toml`; single-value, so an existing notify is
  reported as a conflict and never overwritten), and Cursor
  (`~/.cursor/hooks.json` stop, status kept in payload). Panel
  监听 page shows a per-adapter note and disables the switch on
  conflict. Events: `claude.task_stop` / `claude.notification`,
  `codex.task_stop`, `cursor.task_stop`.

## 0.10.19 - 2026-12-13

- Software hook listeners （监听）: local software can now report
  events to the Agent instead of the Agent polling screenshots.
  New event bus (`events.py`): ring buffer + `events.jsonl`
  persistence, `GET /events` query and `GET /events/wait`
  long-poll, ingest via a separate local ingest token (never the
  main control token) with rate limiting and a file-drop fallback
  for sandboxed hooks.
- First adapter: Trae CN. Panel 监听 page detects it and toggles
  the official Trae hooks (`~/.trae-cn/hooks.json` Stop +
  Notification), merging only our marked entries (user hooks are
  preserved, original backed up, uninstall removes exactly ours).
  Events arrive as `trae.task_stop` / `trae.notification`.
- Client `events()` / `wait_event()` / `adapters()` and MCP tools
  `events`, `wait_event`, `adapters`.

## 0.10.18 - 2026-12-12

- Fix panel stop/restart doing nothing: the service process is
  `FastMesh.exe --service`, which the PID guard did not recognise,
  so stop never killed it and restart spawned a second service
  that could not bind. Identification now requires `--service`
  (window/tray processes and reused PIDs never match) and checks
  process creation time against the state file.
- Panel start/stop/restart now report real results: transitional
  status （正在启动/停止/重启…), buttons lock with a spinner on
  click, success/failure toasts with the failure reason. Restart
  aborts if the old service cannot be stopped and verifies the
  new PID replaced the old one.
- Overview polish: friendlier uptime （2 小时 13 分 instead of a
  ticking clock), tabular/mono listen address, PID pill, refined
  card/button/toast states.

## 0.10.17 - 2026-12-12

- Floating bubble redesign: always visible while the service runs,
  showing the current operation (Agent 等待操作 / 查看屏幕 /
  操作桌面 / 操作文件 with filename and real upload progress /
  执行命令 / 读取系统信息 / 操作失败 / 未授权请求被拒绝).
  No connection/heartbeat states; /health does not trigger display.
- Screen-edge ring only for mouse/keyboard takeover (breathing
  blue, at least one full cycle) and the user-takeover lock
  (steady amber).
- User-grabs-control lock: low-level mouse/keyboard hooks ignore
  injected Agent input; physical input during an Agent GUI session
  pauses the Agent. GUI-mutating routes return HTTP 423
  USER_TAKEOVER with an instruction; new GET /gui/control-state and
  GET /gui/wait-resume long-poll. Click the bubble (or tray
  让 Agent 继续) to resume after a 1s grace; agents must
  re-screenshot before acting. Panel toggle `takeover_pause`
  (default on); bubble/ring toggles unchanged.
- Mouse moves now go through SendInput (injected flag) instead of
  SetCursorPos; drag/typing abort mid-operation on user takeover.
  MCP adapter surfaces USER_TAKEOVER as readable tool output and
  gains control_state/wait_resume tools (28 total).

## 0.10.0 - 2026-12-11

- Panel rebuilt on pywebview (WebView2) + HTML/CSS with Lucide
  icons; tkinter panel removed. Blue/white high-contrast design:
  white sidebar with icon nav and pill selection, rounded cards,
  status metrics, toggle switch for autostart. Display name is
  FastMesh (1211 stays in the project/repo name). Tray menu is
  owner-drawn with explicit colours. See THIRD_PARTY_NOTICES.md.

## 0.9.1 - 2026-12-11

- Fix blank tray right-click menu: under the Windows 11 dark theme
  the classic `MF_STRING` popup rendered its background but not its
  item text (white on white). Menu items are now owner-drawn with
  explicit colours (dark text on white, white on blue when
  selected), so 打开主窗口 / 启动·停止服务 / 退出 are always visible.
## 0.9.0 - 2026-12-11

Desktop app release: a normal launchable program with a visible
window, a resident background service and a system-tray icon.

- Double-click opens the main window (tkinter, blue/white, Chinese):
  service status / bind address / version / uptime, start / stop /
  restart, autostart toggle (logon scheduled task), token masked
  with copy + regenerate (confirmation; old token dies on restart),
  allowed-IP editor, live log tail, links to API docs and homepage.
- Closing the window minimises to the tray (native Win32
  Shell_NotifyIcon via ctypes, no new dependency); the service keeps
  running. Tray menu: 打开主窗口 / 启动·停止服务 / 退出. Only 退出
  stops the service, after an explicit confirmation.
- GUI and service are separate processes: the shell spawns/attaches
  via a state file (`service.json`) + health probe, so a GUI crash
  does not kill the API. Single-instance shell; relaunching wakes
  the existing window, `--tray` relaunch only revives the service.
- Run modes: no args = window, `--tray` = tray + service (logon
  task now uses this), `--service` = headless service (unchanged
  behaviour), `--help` / `--version`. Client and MCP untouched.
- Installer: desktop + Start-menu shortcuts, optional autostart,
  post-install tray launch; uninstall stops shell + service, removes
  the task and asks whether to keep config / token / logs.
- Config lookup also checks one level above the exe (portable
  `dist/` layout). 11 new unit tests for the headless control logic.

## 0.8.1 - 2026-12-11

Optimisation round, no new features:

- Dropped the `pyautogui` dependency: mouse/keyboard input is now
  native Win32 via ctypes (`win_input.py`), GUI code split into
  routes (`gui.py`) + `windows.py` + `clipboard.py`.
- Screenshot defaults to JPEG quality 80 (was PNG; full-screen PNG
  measured 2.0MB / ~43s over the tunnel vs 0.39MB JPEG).
- JSON responses over 1KB are gzipped (element/window lists ~9x
  smaller); streaming, screenshot and download responses exempt.
- Python client reuses one keep-alive connection, negotiates gzip,
  retries idempotent requests with backoff, and uses per-method
  timeout tiers. POSTs are never auto-retried.
- Unified error body `{detail, code, message}` (detail unchanged
  for compatibility); failed-auth rate limit (10/min/IP, then 429);
  audit log rotation tightened to 2MB x 3.
- Server keep-alive raised to 120s (uvicorn's 5s default dropped
  pooled connections while large responses crossed slow tunnels).
- Element enumeration defaults tightened (max_elements 300),
  automation_id lookups stop at the match, value pattern fetched
  only for the matched element; monitor list cached 10s.
- Ruff lint config and fixes; consistency tests pin docs/API.md,
  docs/openapi.json, live routes and MCP tools together.
- New `docs/STRUCTURE.md`: project layout for maintainers without
  an IDE. Fixed SKILL.md screenshot path (`/screenshot`).

## 0.8.0 - 2026-12-11

- GUI element location via Windows UI Automation (`uiautomation`
  package): `GET /gui/elements` enumerates a window's element tree
  (name/control_type/automation_id/rect/enabled, depth and count
  capped), `POST /gui/element/click` and `/gui/element/focus` act by
  name/automation_id/control_type (Invoke pattern first, coordinate
  fallback; 404 absent, 409 with candidates when ambiguous, 403 for
  elevated windows). Prefer elements over screenshot coordinates.
- Streaming command output: `POST /exec/stream` returns NDJSON events
  (start/stdout/stderr/heartbeat/exit) as lines are printed; the task
  is persisted like a normal `/exec`, timeout and client disconnect
  kill the process tree. Client `exec_stream`, CLI `exec --stream`,
  MCP `exec_stream` (collected transcript).
- Resumable file transfer: chunked upload sessions
  (`/files/upload-session/*`, keyed by path+size+sha256 so re-init
  resumes, per-chunk and whole-file SHA256 verification, 7-day
  expiry), `Range` support on `/files/download` (206), and
  `GET /files/stat`. Client/CLI `upload`/`download` resume
  automatically.

## 0.7.1 - 2026-12-11

- Agent integration layer: `SKILL.md` (agent-readable skill),
  `docs/AGENT.md` (onboarding guide: overlay join, env config, GUI
  workflow, UAC/lock stop rules, file-transfer strategy, recovery).
- MCP adapter `fastmesh1211-mcp` (stdio, optional dependency
  `pip install ".[mcp]"`): health/state/windows/screenshot/input/
  clipboard/launch/exec/files as MCP tools. Main service unaffected
  when MCP is not installed.
- `examples/`: Python client, curl, OpenAI-style tool JSON, MCP client
  config, `.env.example` (placeholders only).
- Python client gained file list/download/upload-raw helpers.

## 0.7.0 - 2026-12-11

- Renamed from muse-agent to **FastMesh1211** (FastMesh + naming date,
  to stand apart from same-named projects): package `fastmesh1211`,
  commands `fastmesh1211` / `fastmesh1211-client`, exe
  `fastmesh1211.exe`, scheduled task `FastMesh1211`, environment
  prefix `FASTMESH1211_*`, token header `X-FastMesh-Token`.
- Compatibility kept: legacy `MUSE_AGENT_*` environment variables,
  legacy `X-Muse-Token` header, and the pre-rename data directory are
  honoured as fallbacks.
- Positioning: a private-network API endpoint for any personal agent
  (overlay VPN intranet + FastAPI bound to the private address only,
  token + IP allowlist, SSH as the recovery path).
- Added blue/white mesh-F icon (`assets/icon.svg|png|ico`), embedded
  in the PyInstaller exe and the Inno Setup installer.
- Inno Setup installer script verified compiling with Inno Setup
  6.7.3 (`ISCC.exe installer\fastmesh1211.iss`). Binaries remain
  unsigned; verify SHA256 before running.

## 0.6.0 - 2026-12-11

- Split the single-file service into a `src/muse_agent` package
  (config, security, tasks, files, system, screenshot, GUI, client, CLI).
- Externalised configuration: config file + `MUSE_AGENT_*` environment
  overrides; safe loopback default; first run generates and stores a token.
- Added Python client library and `muse-agent-client` command-line tool.
- Added unit tests, offline OpenAPI document, API documentation,
  PyInstaller spec and Inno Setup installer script.
- Behaviour and security model unchanged from 0.5.0.

## 0.5.0 - 2026-12-11

- GUI phase 4: desktop state (lock/UAC detection), window rect/focus,
  scroll, drag, clipboard, launch-and-wait, screenshot crop/monitor.

## 0.4.0 - 2026-12-11

- Transfer optimisation: gzip, raw upload, zip batch transfer.

## 0.3.0 - 2026-12-11

- Hardening: docs endpoints off, audit log with redaction, IP allowlist,
  task persistence, detached exec with process-tree kill, single instance.

## 0.2.0 - 2026-12-11

- System info, screenshot, GUI move/click/type/key/windows.
