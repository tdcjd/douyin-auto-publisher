@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
set "LOG=@@LOG@@"
set "STAGE=@@STAGE@@"
set "APP=@@APP@@"
set "PID=@@PID@@"
set "WANT=@@WANT@@"
set "RES=@@RES@@"
echo [%date% %time%] updater v2 start (wait pid %PID%) >> "%LOG%"
:waitpid
if "%PID%"=="0" goto pidgone
tasklist /FI "PID eq %PID%" 2>nul | findstr /C:"%PID%" >nul
if not errorlevel 1 (
  timeout /t 1 /nobreak >nul
  goto waitpid
)
:pidgone
echo [%date% %time%] main exited, kill leftovers >> "%LOG%"
taskkill /IM DouyinPublisher.exe /F >> "%LOG%" 2>&1
timeout /t 2 /nobreak >nul
echo RESULT=FAIL> "%RES%"
echo ERROR=not started>> "%RES%"
set /a TRIES=0
:copyagain
set /a TRIES+=1
echo [%date% %time%] robocopy try !TRIES! >> "%LOG%"
robocopy "%STAGE%" "%APP%" /E /R:5 /W:2 /NFL /NDL /NJH /NJS /XD "%APP%\data" >> "%LOG%" 2>&1
set RC=!ERRORLEVEL!
echo [%date% %time%] robocopy rc=!RC! >> "%LOG%"
if !RC! GEQ 8 (
  if !TRIES! LSS 6 (
    timeout /t 3 /nobreak >nul
    goto copyagain
  )
)
set GOT=
if exist "%APP%\_internal\version.txt" set /p GOT=<"%APP%\_internal\version.txt"
echo [%date% %time%] version now=!GOT! want=%WANT% >> "%LOG%"
if /I "!GOT!"=="%WANT%" (
  echo RESULT=OK> "%RES%"
  echo VERSION=!GOT!>> "%RES%"
  goto launch
)
echo RESULT=FAIL> "%RES%"
echo ERROR=files not replaced (version !GOT! expected %WANT%)>> "%RES%"
echo VERSION=!GOT!>> "%RES%"
:launch
echo [%date% %time%] launch app >> "%LOG%"
start "" "%APP%\@@EXE@@"
exit /b 0
