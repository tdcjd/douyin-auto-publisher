@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   工程体检（语法 / 结构 / 自检 / 界面冒烟）
echo ============================================
echo.
if not exist ".venv\Scripts\python.exe" (
  echo [x] 没找到 .venv，请先在这个目录建虚拟环境
  pause
  exit /b 1
)
".venv\Scripts\python.exe" tools\health_check.py --ui
echo.
pause
