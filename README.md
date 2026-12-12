# FastMesh1211

![FastMesh](assets/icon.png)

让你的 Agent 控制你的 Windows 电脑：跑命令、传文件、截图、点鼠标、打字。

原理很简单：电脑和 Agent 先用 VPN 组一个私有内网，FastMesh 在内网里开一个 HTTP 接口，Agent 调接口，电脑执行。公网不开任何端口。

## 快速开始

### 1. 组内网

装 [Tailscale](https://tailscale.com/download)：电脑装一份，Agent 所在机器装一份，登录同一个账号。两台机器会各拿到一个 `100.x.x.x` 地址，能互相 ping 通就行。

ZeroTier、WireGuard、Headscale 也可以，能组内网就行。

### 2. 装 FastMesh

到 [Releases](https://github.com/wulaxy/fastmesh1211/releases) 下载安装包，装完打开。面板里能看到服务状态、Token、允许访问的 IP。

在设置里把监听地址改成电脑的 Tailscale 地址（`100.x.x.x`），允许 IP 填 Agent 机器的 Tailscale 地址。保存，重启服务。

安装包暂未签名，SmartScreen 拦的话点「更多信息 → 仍要运行」。

### 3. 把接入包给 Agent

面板左侧「接入」页，点导出，桌面上会生成 `FastMesh-AgentKit.zip`，里面有接口说明、客户端代码和你的连接配置（地址 + Token）。

把这个 zip 拖给你的 Agent，跟它说一句「解压，按里面的说明连我的电脑」。它读完就会自己连。

Token 重置了、IP 变了，重新导出一份就行。

## 安全

- Token 等于这台电脑的完整控制权，当密码保管。接入包里有 Token，别发给别人。
- 默认只监听 `127.0.0.1`。改成内网地址后，只有允许 IP 里的机器能连，还要带 Token。
- 不要绑 `0.0.0.0`，不要把端口映射到公网。接口本身没有 TLS，加密靠 VPN 隧道。
- 服务用普通权限跑。UAC 弹窗、锁屏它碰不了，要你自己点，这是故意的。
- Agent 操作时屏幕边缘有光晕、顶部有「Agent 控制中」气泡，设置里可以关。

## 配置

配置文件 `config.json`，在安装目录里：

```json
{
  "host": "100.x.x.x",
  "port": 8001,
  "token": "",
  "allowed_ips": ["127.0.0.1", "100.y.y.y"]
}
```

`token` 留空首次启动会自动生成。环境变量 `FASTMESH1211_HOST`、`_PORT`、`_TOKEN`、`_ALLOWED_IPS` 可以覆盖配置文件。

## 接口

常用几个：

- `GET /health` 健康检查，不用 Token
- `POST /exec` 跑命令，`/exec/stream` 流式输出
- `POST /files/upload`、`GET /files/download` 传文件，支持断点续传
- `GET /screenshot` 截图
- `POST /gui/click`、`/gui/type`、`/gui/key` 鼠标键盘
- `GET /gui/windows`、`/gui/elements` 窗口和控件列表

全部接口见 [docs/API.md](docs/API.md)，Agent 接入说明见 [docs/AGENT.md](docs/AGENT.md)，也可以用 MCP（`fastmesh1211-mcp`）或 Python 客户端，示例在 `examples/`。

## 服务停了怎么办

没有看门狗，停了就是停了。SSH 登录电脑，跑 `schtasks /run /tn FastMesh1211` 重新拉起来；或者直接双击桌面图标。日志在安装目录 `logs/agent.log`。

## 从源码跑

```powershell
py -m venv .venv
.venv\Scripts\pip install -e ".[desktop]"
.venv\Scripts\python app.py
```

打包：`pyinstaller installer/fastmesh1211.spec --noconfirm`，安装包用 Inno Setup 编译 `installer/fastmesh1211.iss`。

## License

MIT

## Code signing policy

Free code signing provided by [SignPath.io](https://signpath.io),
certificate by [SignPath Foundation](https://signpath.org).

- **Authors / reviewers:** [@wulaxy](https://github.com/wulaxy) is the
  sole author and reviewer of this project.
- **Approvers:** release builds are approved manually by @wulaxy
  before signing.
- **Privacy:** this program does not transfer any information to
  other networked systems unless specifically requested by the user
  or the person installing or operating it. It binds only to the
  address configured by the user (loopback by default) and serves
  only clients presenting the user's token from allowlisted IPs.
