"""Process entry point: desktop shell by default, service on demand.

- ``fastmesh1211`` / double-click: main window (starts the service)
- ``fastmesh1211 --tray``: hidden in the system tray + service
  (logon scheduled task)
- ``fastmesh1211 --service``: headless HTTP service only (original
  behaviour; the shell spawns this as a separate process)
"""
from __future__ import annotations

import sys

from . import __version__
from .control import parse_mode

USAGE = """FastMesh1211 — 给个人 Agent 的私有内网接口

用法:
  fastmesh1211            打开主窗口（同时启动后台服务）
  fastmesh1211 --tray     最小化到系统托盘运行（开机自启）
  fastmesh1211 --service  仅运行后台 HTTP 服务（无窗口）
  fastmesh1211 --version  显示版本
  fastmesh1211 --selftest [结果.json]  冒烟测试：查打包依赖是否齐全
  fastmesh1211 --help     显示本说明
"""


def main(argv: list[str] | None = None) -> int:
    mode = parse_mode(argv)
    if mode == "help":
        print(USAGE)
        return 0
    if mode == "version":
        print(f"FastMesh1211 {__version__}")
        return 0
    if mode == "selftest":
        from .selftest import main as selftest_main

        return selftest_main(argv)
    if mode == "service":
        from .service import run_service

        return run_service()
    from .desktop import run_desktop

    return run_desktop(start_hidden=(mode == "tray"))


if __name__ == "__main__":
    sys.exit(main())
