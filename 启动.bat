@echo off
chcp 65001 >nul
title 券商合规智能体平台
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 python，请先安装 Python 3.10+ 并加入 PATH。
  pause
  exit /b 1
)
python run.py %*
if errorlevel 1 (
  echo.
  echo [提示] 服务异常退出，请查看上方日志。
  pause
)
