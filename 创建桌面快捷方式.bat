@echo off
chcp 936 >nul 2>nul
title 创建桌面快捷方式 - 抖音多账号自动发布台
setlocal

rem %~dp0 是本脚本所在目录（结尾自带反斜杠）
set "HERE=%~dp0"
set "EXE=%HERE%DouyinPublisher.exe"

echo ============================================================
echo   抖音多账号自动发布台 - 创建桌面快捷方式
echo ============================================================
echo.

if not exist "%EXE%" (
  echo [错误] 在这个文件夹里没找到 DouyinPublisher.exe
  echo.
  echo        当前文件夹：%HERE%
  echo.
  echo   请确认：解压出来的整个文件夹要放在一起，
  echo   不要把 exe 单独拿出来（它需要旁边的 _internal 文件夹）。
  echo.
  pause
  exit /b 1
)

echo   程序位置：%EXE%
echo   正在创建桌面快捷方式...
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$desktop = [Environment]::GetFolderPath('Desktop');" ^
  "$lnkPath = Join-Path $desktop '抖音多账号自动发布台.lnk';" ^
  "$lnk = $ws.CreateShortcut($lnkPath);" ^
  "$lnk.TargetPath = '%EXE%';" ^
  "$lnk.WorkingDirectory = '%HERE%';" ^
  "$lnk.IconLocation = '%EXE%,0';" ^
  "$lnk.Description = '抖音多账号自动发布台';" ^
  "$lnk.Save();" ^
  "if (Test-Path $lnkPath) { Write-Host '  [成功] 快捷方式已放到桌面' -ForegroundColor Green;" ^
  "  Write-Host ('  ' + $lnkPath) } else { Write-Host '  [失败] 没能创建快捷方式' -ForegroundColor Red; exit 1 }"

if errorlevel 1 (
  echo.
  echo   [失败] 创建快捷方式时出错了。
  echo          可以手动来：右键 DouyinPublisher.exe - 发送到 - 桌面快捷方式
  echo.
  pause
  exit /b 1
)

echo.
echo ============================================================
echo   搞定！回桌面双击「抖音多账号自动发布台」就能用了。
echo.
echo   提醒：以后不要单独拖动 exe 文件，
echo         要移动就把**整个文件夹**一起移动，
echo         移动完再运行一次本脚本重建快捷方式。
echo ============================================================
echo.
pause
endlocal
