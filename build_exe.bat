@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 打包抖音发布台

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo ============================================================
echo   打包成 Windows 桌面软件（.exe）
echo ============================================================
echo.

echo [1/4] 安装 PyInstaller ...
"%PY%" -m pip install pyinstaller --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo [错误] PyInstaller 安装失败
  pause & exit /b 1
)

echo.
echo [2/4] 清理旧产物 ...
if exist build rmdir /s /q build
set "DATABAK=%TEMP%\dy_dist_data_backup"
if exist "%DATABAK%" rmdir /s /q "%DATABAK%"
if exist "dist\DouyinPublisher\data" (
  echo       先把 dist 里的 data 备份出来，免得删掉你正在用的账号 / API Key / 聊天记录
  move /y "dist\DouyinPublisher\data" "%DATABAK%" >nul
)
if exist dist rmdir /s /q dist

echo.
echo [3/4] 开始打包（第一次大约 3~8 分钟，请耐心等待）...
"%PY%" -m PyInstaller douyin_publisher.spec --noconfirm
if errorlevel 1 (
  echo [错误] 打包失败，请把上面的报错发给开发者
  pause & exit /b 1
)

echo.
echo [3.5/4] 放说明文档 ...
if exist "使用说明.txt" (
  copy /y "使用说明.txt" "dist\DouyinPublisher\使用说明.txt" >nul
) else (
  echo [提示] 没找到 使用说明.txt，跳过
)
if exist "功能说明书.txt" (
  copy /y "功能说明书.txt" "dist\DouyinPublisher\功能说明书.txt" >nul
) else (
  echo [提示] 没找到 功能说明书.txt，跳过
)

rem 还原你自己的数据（账号 / API Key / 聊天记录）
if exist "%DATABAK%" (
  echo       还原你之前的 data 目录 ...
  move /y "%DATABAK%" "dist\DouyinPublisher\data" >nul
)

echo.
echo [4/4] 压缩成可分发的 zip ...
echo       （先把 data 目录挪出包外，避免把自己的 API Key / 聊天记录 / 账号打进去）
set "PKGDIR=dist\DouyinPublisher"
set "HOLDDIR=%TEMP%\dy_pkg_data_hold"
if exist "%PKGDIR%\data" (
  if exist "%HOLDDIR%" rmdir /s /q "%HOLDDIR%"
  move /y "%PKGDIR%\data" "%HOLDDIR%" >nul
  set "HELD=1"
)
powershell -NoProfile -Command "Compress-Archive -Path 'dist\DouyinPublisher' -DestinationPath 'dist\DouyinPublisher-win64.zip' -Force"
set "ZIPERR=%errorlevel%"
if defined HELD (
  move /y "%HOLDDIR%" "%PKGDIR%\data" >nul
)
if not "%ZIPERR%"=="0" (
  echo [提示] 压缩失败，可以手动把 dist\DouyinPublisher 文件夹压缩后发给朋友
) else (
  echo      已生成： dist\DouyinPublisher-win64.zip（不含你的个人数据）
)

echo.
echo ============================================================
echo  打包完成！
echo.
echo   程序目录： dist\DouyinPublisher\
echo   主程序  ： dist\DouyinPublisher\DouyinPublisher.exe
echo   分发包  ： dist\DouyinPublisher-win64.zip
echo.
echo  把 zip 发给朋友，解压后双击 DouyinPublisher.exe 就能用，
echo  数据（账号/素材）会存在 exe 旁边的 data 目录里。
echo ============================================================
pause
