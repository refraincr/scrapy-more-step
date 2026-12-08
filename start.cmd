@echo off
setlocal
cd /d "%~dp0"
uv run --locked --no-dev python -m procurement_collector
if errorlevel 1 pause
