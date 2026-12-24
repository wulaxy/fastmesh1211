# FastMesh1211 项目结构

给没有 IDE、只看文件和文档的维护者：这页讲清每个目录和模块干什么、
一个请求怎么流过系统、怎么构建和测试。

## 一句话

FastMesh1211 把一台 Windows 电脑变成个人 Agent 可调用的 HTTP API：
Agent 在别处思考，服务在这台电脑上执行（跑命令、传文件、截图、
操作桌面）。服务只监听私有内网地址（overlay VPN 组网），设备
绑定鉴权（主人面板批准）+ IP 白名单，SSH 是服务停了时的恢复通道。

## 目录树

```
fastmesh1211/
├── README.md              使用者入口（GitHub 首页，必须在根目录）
├── pyproject.toml         包元数据、依赖、命令入口（工具要求根目录）
├── LICENSE / AGENTS.md    许可证识别 / Agent 工具约定（必须在根目录）
├── assets/                图标 icon.svg / icon.png / icon.ico
├── docs/
│   ├── API.md             全部 HTTP 接口清单（紧凑版）
│   ├── API-details.md     Operation 协议/intent 车道长文与历史节
│   ├── AGENTS.md           Agent 侧接入指南（中文）
│   ├── STRUCTURE.md       本文件
│   ├── CHANGELOG.md       每版改了什么
│   ├── agent-details.md    Agent 细节（按需读）
│   ├── THIRD_PARTY_NOTICES.md 第三方声明
│   └── config.example.json 配置示例（真实 config 不进仓库）
├── agentkit/              接入包一份源 SOURCE.md + render.py 渲染四份
├── examples/              Python / curl / MCP / 工具 JSON 接入示例
├── installer/
│   ├── entry.py           PyInstaller 入口
│   ├── fastmesh1211.spec  PyInstaller 打包配置（onedir）
│   ├── fastmesh1211.iss   Inno Setup 安装包脚本
│   └── install-task.ps1 / uninstall-task.ps1   计划任务注册/注销
├── scripts/               app.py/launcher.py/run.bat 薄入口 + requirements.txt
│                            + prune_task_backlog.py（积压清理）+ bench_token.py（字节基准）
├── skills/                由 SOURCE.md 渲染（render.py --write-skills）
├── src/fastmesh1211/      全部源码（见下）
└── tests/
    ├── unit/              单元测试（pytest 默认跑这个）
    └── integration/       真机集成脚本（手动跑，不进 CI）
```

本地私有的东西（真实配置、部署脚本、dist 产物）放在
`local/` 和 `dist/`，都被 `.gitignore` 排除，不进仓库。

## 源码模块（src/fastmesh1211/）

| 模块 | 职责 |
|---|---|
| `__main__.py` | 进程入口：按参数分发窗口 / 托盘 / 纯服务三种模式 |
| `desktop.py` | 主窗口（pywebview，蓝白中文）：状态、启停、监听页（适配器开关+最近事件）、自启/气泡/光晕/接管暂停开关、Agent 身份与设备绑定、允许 IP、日志、接入包导出；关窗最小化到托盘 |
| `tray.py` | 原生 Win32 系统托盘图标（ctypes Shell_NotifyIcon，零新依赖）：右键菜单、气泡通知、服务看门狗（挂死自动复活） |
| `control.py` | 桌面外壳的无头逻辑：服务状态文件、健康探活、启停子进程、配置编辑（IP 等）、计划任务命令；可单测 |
| `service.py` | 后台服务模式（`--service`）：单实例互斥、状态文件、起 uvicorn，并拉起 activity 运行时（气泡/光晕/钩子、设置热加载、托盘恢复标记） |
| `app.py` | FastAPI 工厂：中间件（IP 白名单、审计日志、选择性 gzip）、统一错误格式、挂载各路由 |
| `config.py` | 配置加载：环境变量 > 配置文件 > 安全默认值；运行数据在安装目录 `data/`（旧根目录文件首次启动自动迁移），`exchange/` 留根目录且可在面板自定义 |
| `core.py` | 全局 settings、审计日志（轮转 2MB×3）、psutil 可选导入 |
| `security.py` | 设备绑定鉴权→Agent 身份、日志脱敏（参数/查询串打码） |
| `agents.py` | 多 Agent 注册表（身份/能力/设备绑定，旧凭据字段迁移剥除）、详细设置（显示名/能力勾选，面板改、服务端执行前拦截）、在场事实、GUI 租约仲裁 |
| `errors.py` | 统一错误体 `{detail, code, message}` |
| `tasks.py` | 命令执行：`/exec` 后台任务、`/exec/stream` NDJSON 流式、任务落盘、超时杀进程树 |
| `files.py` | 文件上传/下载/列表/压缩包，分片断点续传会话，Range 下载 |
| `screenshot.py` | 截图（默认 JPEG，可裁剪/选显示器）、显示器枚举（10 秒缓存） |
| `gui.py` | GUI 路由层：move/click/type/key/scroll/drag/focus/windows/clipboard/launch/sequence，只做校验和日志；桌面状态逻辑 `desktop_state()` 供 snapshot 用 |
| `lifecycle.py` | GUI 串行调度锁 + sequence/launch 的 request_id 幂等注册表（落盘，unknown 状态诚实报告） |
| `waitcond.py` | `POST /wait` 条件长轮询：窗口/元素/事件/接管状态 |
| `snapshot.py` | `GET /snapshot` 一次拿全状态，include=elements,screenshot 组合重型部分；`/observe` 语义过滤、`since` 差量、`probe=1` L0 未变短路、`brief=1` 摘要 |
| `results.py` | 工具结果存储：`brief` 观察/截图的内存载荷（TTL 10 分钟、8MB/条、48MB 总量），`GET /results/{result_id}` 按身份取回 |
| `win_input.py` | 原生 Win32 输入（ctypes SendInput）：鼠标、滚轮、拖拽、按键、Unicode 打字；移动走 SendInput 带 injected 标记，可中断拖拽/打字 |
| `windows.py` | 窗口枚举、激活/聚焦、桌面状态（锁屏/UAC 检测）、DPI |
| `clipboard.py` | 剪贴板文本读写、剪贴板粘贴打字兜底 |
| `uia.py` | UI Automation 元素枚举与按名点击/聚焦；管理员窗口返回 403 |
| `system.py` | `/system`：CPU、内存、磁盘、进程 |
| `events.py` | 软件事件总线：环形缓冲 + `events.jsonl` 落盘、摄入（仅本机来源、限速、文件投递兜底）、`GET /events` 查询与 `/events/wait` 长轮询 |
| `adapters.py` | 钩子适配器注册表（声明式、内置，不加载任意插件代码）：检测/安装/卸载/冲突报告/事件映射；Trae CN、Claude Code、Codex、Cursor、WorkBuddy、MiniMax Code、OpenCode 适配器，只合并自己标记的条目；Codex notify 被占用时链式转发、关闭恢复 |
| `client.py` | Python 客户端库：长连接复用、gzip、幂等重试、断点续传 |
| `cli.py` | `fastmesh1211-client` 命令行；紧凑 `snapshot`/`observe`/`act`/`act-sequence` 与按 agent+session 的原子差量状态文件 |
| `mcp_server.py` | MCP 适配器（可选依赖）：核心/高级工具分组，默认只暴露核心集省上下文，stdio |
| `activity.py` | 活动状态机：请求分类（查看/文件/命令/接管…）、气泡显示优先级与保持、用户抢鼠标键盘的锁定（423 USER_TAKEOVER）、wait-resume 长轮询；纯逻辑可单测 |
| `overlay.py` | 顶部气泡 + 气泡光晕（单个小分层窗口，事件驱动，不进截图）与低级鼠标/键盘钩子（忽略 injected 事件）；气泡仅锁定态可点 |
| `util.py` | 小工具（字节解码、输出截断） |

分层原则：路由模块（gui/tasks/files/uia/screenshot/system）只做
参数校验、调机制层、写审计日志；机制层（win_input/windows/
clipboard）不依赖 FastAPI，可以单独测。Windows 专属代码只在调用
时碰 `ctypes.windll`，所以在 Linux 上也能 import 全部模块、跑单元
测试和生成 OpenAPI。

## 一个请求怎么流

以 `POST /gui/click` 为例：

1. 请求经 overlay 内网到达 uvicorn，只绑内网地址，公网无端口。
2. `app.py` 中间件先查 IP 白名单，不在名单直接 403。
3. 路由依赖 `security.require_auth` 按来源 IP 查设备绑定，
   未绑定零权限（只能申请绑定/查状态）。
4. `gui.py` 校验按钮和坐标范围，调 `win_input.click`
   （SetCursorPos + SendInput）。
5. 响应 JSON 返回；大于 1KB 的 JSON 响应自动 gzip
   （流式输出、截图、文件下载不压，避免缓冲延迟和 Range 冲突）。
6. 中间件写审计日志：来源 IP、方法、路径（敏感参数打码）、
   状态码、耗时。剪贴板内容、密钥永不进日志。

错误统一返回 `{"detail": ..., "code": ..., "message": ...}`，
`detail` 保持历史格式兼容旧客户端，`code` 是稳定机器可读名
（如 `unauthorized`、`not_found`、`rate_limited`）。

## 部署形态

- **桌面软件**（0.9.0 起）：双击打开主窗口，关闭最小化到系统
  托盘，后台服务常驻；托盘右键可打开窗口、启停服务、退出
  （退出才停服务，有确认）。GUI 与服务是两个进程，GUI 崩了
  服务不受影响；重复双击只唤起已有窗口。
- **源码直跑**：venv + `python scripts/app.py`（主窗口）/ `--tray`
  （托盘）/ `--service`（纯后台），或 `pip install .` 后
  `fastmesh1211` 命令。计划任务登录自启走 `--tray`、普通权限
  运行（不要提权：UAC 安全桌面和管理员窗口本来就该由人确认）。
- **便携 exe**：PyInstaller onedir 文件夹（`FastMesh.exe` + `_internal/`，单文件每次启动解压太慢已弃用），无控制台
  窗口，运行数据（config/身份/日志/任务/钩子）全在 `data/`，`exchange/` 与 exe 同级；旧版根目录数据首次启动自动迁入 `data/`。
- **安装包**：Inno Setup 编译的 per-user 安装包（免管理员），
  桌面/开始菜单快捷方式、可选开机自启；卸载停服务、删计划
  任务，并询问是否保留配置/身份绑定/日志。产物未做代码签名，
  靠 SHA256 校验。
- **Agent 侧**：装 Python 客户端或 MCP 适配器，配
  `FASTMESH1211_URL` / `FASTMESH1211_AGENT_ID` 环境变量，
  申请设备绑定、主人批准后读 `skills/SKILL.md` 即可操作。

## 构建与测试

```bash
pip install -e ".[dev]"     # 开发依赖：pytest、httpx、pyinstaller、ruff
pytest                      # 单元测试（tests/unit）
ruff check src/ tests/      # lint
pyinstaller installer/fastmesh1211.spec --noconfirm   # Windows 上打 exe
dist\FastMesh\FastMesh.exe --selftest selftest.json   # 冒烟测试：退出码 0、全 ok 才算打包成功
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" installer\fastmesh1211.iss
```

一致性有测试兜底：`tests/unit/test_optimization.py` 校验
`docs/API.md` 与实际路由一致、MCP 工具与客户端方法对应。

真机集成脚本在 `tests/integration/`，需要在目标 Windows 电脑上
手动跑（会真的动鼠标键盘），不要在日常开发机上无脑执行。
