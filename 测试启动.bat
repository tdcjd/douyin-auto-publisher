@echo off
chcp 936 >nul
cd /d "%~dp0"
title 主体项目 - 测试用

echo ============================================================
echo   这是在【主体项目】里直接跑，用来测试新功能
echo   不打包、不生成 exe、不上传服务器
echo ============================================================
echo.

if not exist ".venv\Scripts\pythonw.exe" (
  echo [X] 找不到 .venv，请在项目根目录运行
  pause
  exit /b 1
)

echo  检查 5000 端口...
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 5000 -State Listen -ErrorAction SilentlyContinue; if ($c) { Stop-Process -Id $c[0].OwningProcess -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; Write-Host '  已清掉占用端口的旧进程' } else { Write-Host '  端口空闲' }"

echo.
echo  启动服务...
start "" ".venv\Scripts\pythonw.exe" app.py

echo  等它就绪（最多 25 秒）...
powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 25;$i++){ try{ $r=Invoke-WebRequest -Uri 'http://127.0.0.1:5000/api/state' -TimeoutSec 2 -UseBasicParsing; if($r.StatusCode -eq 200){$ok=$true;break} }catch{}; Start-Sleep -Seconds 1 }; if($ok){Write-Host '  OK 服务已就绪'}else{Write-Host '  X 服务没起来'}"

echo.
echo  用【Chrome】以 app 模式打开界面（不用默认浏览器）...
powershell -NoProfile -Command "$c=@(\"$env:ProgramFiles\Google\Chrome\Application\chrome.exe\",\"${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe\",\"$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe\"); $exe=$c | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1; if($exe){ Write-Host ('  用: ' + $exe); Start-Process $exe -ArgumentList '--app=http://127.0.0.1:5000','--start-maximized','--no-first-run' } else { Write-Host '  [X] 没找到 Chrome，改用默认浏览器'; Start-Process 'http://127.0.0.1:5000' }"

echo.
echo ============================================================
echo   已经启动。请在浏览器里：
echo     1. 去【设置】确认百应账号是登录状态
echo     2. 去【选品】页，关键词填 女装，数量填 2
echo     3. 点【抓取热销商品】
echo     4. 看【任务与日志】
echo ============================================================
echo.
echo  关掉这个黑窗口不会关软件。
echo.
pause
