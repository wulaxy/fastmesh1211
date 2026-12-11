@echo off
cd /d %~dp0
if exist muse-agent.exe (
  muse-agent.exe
) else (
  .venv\Scripts\pythonw.exe app.py
)
