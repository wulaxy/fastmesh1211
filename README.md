# FastMesh

![FastMesh](assets/icon.png)

我做了个小东西，让我的 Agent 能用我的 Windows 电脑：跑命令、传文件、看屏幕、点鼠标、打字。

原理很简单：电脑和 Agent 先用 VPN 组一个私有内网，FastMesh 在内网里开一个 HTTP 接口，Agent 调接口，电脑执行。公网不开任何端口，也没有密钥要保管——Agent 的设备在内网里申请绑定，我在面板上点批准，它才能连。

面板里能看到它在干什么：概览、接入 Agent、留言、时间线、监听、设置、关于。多个 Agent 可以同时接进来，身份分开、互相留言，抢鼠标会排队；我抢回鼠标它立刻暂停。顶部气泡写着谁在操作、干了多久，空闲就藏起来。

## 资源占用

思考在云端，电脑只负责执行。Agent 用的是云端服务的额度，比如 Muse 的额度，电脑这边不跑模型、不耗显存。本地只有一个 25MB 的 exe，三个进程加起来内存不到 50MB，闲置时 CPU 基本为零。打游戏、剪视频都不受影响。换模型、换 Agent 也不用动电脑这边，重新导出接入包就行。

## 快速开始

### 1. 组内网（Tailscale）

1. 电脑和 Agent 所在机器都装 [Tailscale](https://tailscale.com/download)，登录**同一个账号**。
2. 登录后每台机器会分配一个 `100.x.x.x` 地址。在 Tailscale 客户端里点开就能看到自己的地址；也可以打开 [管理后台](https://login.tailscale.com/admin/machines)，所有机器和地址都在列表里。
3. 记下两个地址，后面要用：
   - **电脑的地址**（比如 `100.64.0.10`）：FastMesh 的监听地址填这个。
   - **Agent 机器的地址**（比如 `100.64.0.20`）：填进 FastMesh 的允许 IP 白名单。
4. 在 Agent 机器上 ping 一下电脑的地址，通了说明隧道没问题。

ZeroTier、WireGuard、Headscale 也可以，道理一样：两台机器进同一张内网，拿到各自的内网地址。

### 2. 装 FastMesh

1. 到 [Releases](https://github.com/wulaxy/fastmesh1211/releases) 下载安装包，装完打开。安装包暂未签名，SmartScreen 拦的话点「更多信息 → 仍要运行」。
2. 打开左侧「设置」：
   - **监听地址**填电脑的 Tailscale 地址（上面记的第一个），保存后按提示重启服务。
   - **允许访问的 IP** 一行一个，填 Agent 机器的 Tailscale 地址，再加一行 `127.0.0.1`（本机面板要用），保存后重启服务。
3. 回「概览」看服务状态是运行中，就好了。Agent 身份在面板
   「接入 Agent」页管理：Agent 的设备在内网里申请设备绑定，
   你批准后它就以那个 Agent 身份连接，不用保管任何密钥。

白名单的意思：只有名单里的 IP 能连这个接口，名单外的直接拒绝（已绑定设备除外，绑定本身就是批准）。所以只填你自己的机器，别填网段。

### 3. 把接入包给 Agent

面板左侧「接入 Agent」页导出接入包，交换文件夹（设置里可自定义，默认安装目录下 `exchange`）里会生成 `FastMesh-AgentKit.zip`，里面有接口说明和客户端代码。新 Agent 接入只有一条路：① 加入同一个 Tailscale 内网；② 它主动 `POST /device/register` 申请绑定；③ 你在面板批准（选已有身份，或批准时新建并勾能力）；④ 免密钥直接连接。没有手动添加，也没有要保管或转发的密钥。多个 Agent 身份独立，任务互不干扰、GUI 租约仲裁，气泡会显示是谁在操作。

把这个 zip 拖给你的 Agent，跟它说一句「解压，按里面的说明连我的电脑」。它读完就会自己连。

IP 变了，把新地址给对应 Agent 就行；设备换了就让它重新申请绑定。

## 安全

- 设备绑定按 Agent 身份单独授权，能力范围在面板详细设置里勾；绑定只认内网来源、必须你批准、可随时解除。没有要保管或转发的密钥，接入包可以放心转发。未知设备除了申请绑定和查自己的绑定状态，什么都访问不了。
- 默认只监听 `127.0.0.1`。改成内网地址后，只有允许 IP 或已绑定设备能连。
- 不要绑 `0.0.0.0`，不要把端口映射到公网。接口本身没有 TLS，加密靠 VPN 隧道。
- 服务用普通权限跑。UAC 弹窗、锁屏它碰不了，要你自己点，这是故意的。
- 顶部气泡：主体只写谁负责 · 任务短名，上边框断口是运行时长、下边框断口是当前操作；左边圆点看任务状态（绿运行、蓝等待、红受阻/待核对、灰过期），边框和底色看应用状态（蓝正常、绿已恢复、红已暂停/锁定），空闲隐藏；只有接管鼠标键盘时气泡周围闪蓝光。你抢鼠标键盘，Agent 立刻暂停，点气泡让它继续；在 UU 等远程桌面里看不见气泡时，Agent 可以弹窗申请恢复，你点允许才继续。气泡、光晕、接管暂停、申请恢复都能在设置里关。

## 配置

配置文件在安装目录的 `data\config.json`（运行数据都在 `data\` 里，根目录只留程序和 `exchange\`）：

```json
{
  "host": "100.x.x.x",
  "port": 8001,
  "allowed_ips": ["127.0.0.1", "100.y.y.y"]
}
```

环境变量 `FASTMESH1211_HOST`、`_PORT`、`_ALLOWED_IPS` 可以覆盖配置文件。

## 交换文件夹

安装目录根下只有程序、`data\`（运行数据，别手动改）和
`exchange\`（Agent 交流文件）。交换文件夹可在设置里自定义，
接入包默认导出到这里。规矩：每个 Agent 用自己的子目录
（`build/` 构建产物、`deploy/` 部署脚本、`transfer/` 中转、
`tmp/` 临时），协作文件放 `shared/` 并写清是什么、给谁；
正式项目源码不放这里，工作文件也不散落到项目目录。

## 接口

常用几个：

- `GET /health` 健康检查（仅本机与已绑定设备）
- `POST /exec` 跑命令，`/exec/stream` 流式输出
- `POST /files/upload-raw`、`GET /files/download` 传文件，支持断点续传
- `GET /screenshot` 截图
- `POST /gui/click`、`/gui/type`、`/gui/key` 鼠标键盘
- `GET /gui/windows`、`/gui/elements` 窗口和控件列表

全部接口见 [docs/API.md](docs/API.md)，Agent 接入说明见 [docs/AGENTS.md](docs/AGENTS.md)，也可以用 MCP（`fastmesh1211-mcp`）或 Python 客户端，示例在 `examples/`。

## 监听本机软件

面板「监听」页可以给本机软件装钩子：软件完成任务或等待确认时
主动通知 Agent，Agent 长轮询等事件，不用定时截图抽查。目前支持
Trae CN、Claude Code、Codex、Cursor、WorkBuddy、MiniMax Code、
OpenCode，都用各自官方的钩子机制，只合并自己标记的条目，你原有
的配置不受影响，关掉开关即干净卸载。豆包没有本地钩子接口，面板
里会标明暂不支持。注意：Trae 还要在 Trae 设置 > Hooks 里启用
「已配置的 Hooks」并把运行方式选为「本地自动运行」，之后新开的
对话才会触发，只写配置文件不会生效；WorkBuddy 改完要完全退出
再打开；OpenCode 要重启；Codex 的 notify 已被占用时走链式转发，两个通知一起工作，关掉开关恢复原样。

面板会检查 GitHub 上的新版本（概览页提示，关于页可手动检查），
点「下载并安装」才会下载安装包，校验通过后启动安装；不想自动
检查可以在设置里关掉。

## 服务停了怎么办

托盘有看门狗：服务静默挂死会自动复活，崩溃原因写日志。托盘也不在时，SSH 登录电脑跑 `schtasks /run /tn FastMesh1211` 拉起来，或双击桌面图标。日志在安装目录 `data/logs/agent.log`。

## 从源码跑

```powershell
py -m venv .venv
.venv\Scripts\pip install -e ".[desktop]"
.venv\Scripts\python scripts\app.py
```

打包：`pyinstaller installer/fastmesh1211.spec --noconfirm`，打完先跑冒烟测试 `dist\FastMesh\FastMesh.exe --selftest selftest.json`（退出码 0 且结果全 ok 才算打包成功，查的是 PIL、pywebview 这类懒加载依赖有没有漏打包），安装包用 Inno Setup 编译 `installer/fastmesh1211.iss`。

## License

MIT

**电脑上的 exchange（接入时建好）**：在电脑 `exchange_dir` 下建你自己的文件夹
`exchange/<你的 agent id>/`，内分 `build/ deploy/ transfer/ tmp/ agentkit/`：
`build/` 放构建产物，`deploy/` 放部署脚本和日志，`transfer/` 放要传给电脑或从电脑取的文件，
`tmp/` 放临时文件（用完清），`agentkit/` 放你取走的接入包副本。协作文件放
`exchange/shared/` 并写清给谁。自己的东西只放自己文件夹，不动别人的。

**信箱巡查（接入后必须设）**：两层一起设：平台**每 10 分钟定时任务**查信箱，再加一个**每 5 分钟轻量脚本探活**（只看 snapshot 的 mailbox_unread，有未读才唤醒你处理）。每次巡查：电脑在线就
`receive` 读未读、ack 打已读、该回就回（四词：收到/接受/完成/卡住）；
电脑离线或没有未读就静默，不打扰主人。任务做完也顺手查一次信箱。
探活失败先分清电脑关机还是服务死了，不要直接断定关机。
