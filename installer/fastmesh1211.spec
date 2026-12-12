# PyInstaller spec: build on Windows with
#   pyinstaller installer/fastmesh1211.spec --noconfirm
# Produces dist/FastMesh.exe (single file, no console window).
# Double-click opens the desktop window; --tray / --service for
# tray and headless modes. pywebview (WebView2) renders the panel.
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

from PyInstaller.utils.hooks import collect_all
_pil_datas, _pil_binaries, _pil_hidden = collect_all("PIL")

a = Analysis(
    [str(ROOT / "installer" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=_pil_binaries,
    datas=[(str(ROOT / "assets" / "icon.ico"), "assets"),
           (str(ROOT / "assets" / "icon.png"), "assets"),
           (str(ROOT / "agentkit" / "README.md"), "agentkit"),
           (str(ROOT / "SKILL.md"), "."),
           (str(ROOT / "docs" / "AGENT.md"), "docs"),
           (str(ROOT / "docs" / "API.md"), "docs"),
           (str(ROOT / "examples"), "examples"),
           (str(ROOT / "src" / "fastmesh1211" / "mcp_server.py"),
            "src/fastmesh1211"),
           (str(ROOT / "src" / "fastmesh1211" / "client.py"),
            "src/fastmesh1211")] + _pil_datas,
    hiddenimports=["uvicorn.logging", "uvicorn.loops.auto",
                   "uvicorn.protocols.http.auto", "uiautomation", "comtypes",
                   "webview", "webview.platforms.winforms", "clr"] + _pil_hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["test", "unittest", "pydoc", "doctest",
              "pyautogui", "pyscreeze", "mouseinfo", "pygetwindow",
              "pytweening", "pyrect", "pyperclip", "mcp",
              "numpy", "matplotlib", "scipy", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="FastMesh",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "assets" / "icon.ico"),
    version=str(ROOT / "installer" / "version_info.txt"),
)
