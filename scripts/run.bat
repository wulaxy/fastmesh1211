@echo off
cd /d %~dp0..
if exist fastmesh1211.exe (
  fastmesh1211.exe
) else (
  .venv\Scripts\pythonw.exe scripts\app.py
)
