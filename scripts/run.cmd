@echo off
rem 开发态启动 + 自检（可选）。用法见 README。
setlocal
cd /d "%~dp0\.."
set ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/
set ELECTRON_BUILDER_BINARIES_MIRROR=https://npmmirror.com/mirrors/electron-builder-binaries/
if not exist node_modules call npm install --registry=https://registry.npmmirror.com
if /i "%~1"=="check" (
  if "%~2"=="" (
    echo 用法: scripts\check.cmd py   ^(跑 backend\selftest.py，需要 --sample/--flac^)
    exit /b 2
  )
  py backend\selftest.py --sample "%~2" --flac "%~3"
  if errorlevel 1 exit /b 1
)
if /i "%~1"=="smoke" (
  set QQTOOL_SMOKE=1
  call node_modules\.bin\electron.cmd .
  exit /b %errorlevel%
)
if /i "%~1"=="build" (
  call npm run build:exe
  exit /b %errorlevel%
)
call node_modules\.bin\electron.cmd .
