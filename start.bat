@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 抖音多账号自动发布台

echo ============================================================
echo   抖音多账号自动发布台
echo ============================================================
echo.

set "PY="
if exist ".venv\Scripts\python.exe" ( set "PY=.venv\Scripts\python.exe" )

if not defined PY (
  where py >nul 2>nul
  if errorlevel 1 (
    where python >nul 2>nul
    if errorlevel 1 (
      echo [错误] 没有找到 Python，请先安装 Python 3.9+ 并勾选 Add to PATH
      pause
      exit /b 1
    )
    echo [1/3] 创建虚拟环境 .venv ...
    python -m venv .venv
  ) else (
    echo [1/3] 用 Python 3.12 创建虚拟环境 .venv ...
    py -3.12 -m venv .venv || python -m venv .venv
  )
  if not exist ".venv\Scripts\python.exe" (
    echo [错误] 创建虚拟环境失败
    pause
    exit /b 1
  )
  set "PY=.venv\Scripts\python.exe"
) else (
  echo [1/3] 已存在虚拟环境 .venv，跳过创建
)

echo [2/3] 安装依赖（优先用清华镜像，快很多）...
"%PY%" -m pip install -r requirements.txt --disable-pip-version-check --timeout 30 -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo.
  echo [提示] 镜像安装失败，改用官方源重试...
  "%PY%" -m pip install -r requirements.txt --disable-pip-version-check
  if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络
    pause
    exit /b 1
  )
)

echo [3/3] 检查浏览器内核...
"%PY%" -c "import playwright" 2>nul
if errorlevel 1 ( echo [错误] playwright 未安装成功 & pause & exit /b 1 )
echo      （程序会优先使用系统已装的 Edge / Chrome，一般无需额外下载）
"%PY%" -m playwright install chromium

echo.
echo 服务启动中，稍后浏览器访问： http://127.0.0.1:5000
echo 按 Ctrl+C 可停止服务
echo.
"%PY%" app.py

pause
