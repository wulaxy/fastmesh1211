@echo off
cd /d %~dp0..
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "scripts\launcher.py"
) else (
  python "scripts\launcher.py"
)
