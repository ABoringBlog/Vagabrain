@echo off
rem AI Menu launcher (Windows 10/11) - auto-mount AI partition, then open menu.
rem Canonical copy: win11\launch-ai-win.cmd next to the program files
rem Desktop shortcut runs the staged local copy in %LOCALAPPDATA%\ai-win-runtime\
rem because the partition script is unreachable before the partition is mounted.
setlocal
title AI Menu
chcp 65001 >nul 2>&1
set PYTHONUTF8=1
if not defined AI_ROOT set "AI_ROOT=C:\mnt\ai"
set "PENGWIN_EXE=%LOCALAPPDATA%\ai-win-runtime\pengwin.exe"
set "PENGWIN_DEV=\\.\Harddisk1Partition1"
if exist "%LOCALAPPDATA%\ai-win-runtime\pengwin-device.txt" set /p PENGWIN_DEV=<"%LOCALAPPDATA%\ai-win-runtime\pengwin-device.txt"

call :find_python
if defined PY goto :mounted_check
echo Python 3 not found. Installing via winget (Python.Python.3.12)...
where winget >nul 2>&1
if errorlevel 1 goto :no_python
winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
call :find_python
if defined PY goto :mounted_check
:no_python
echo.
echo ERROR: Python 3.8+ is required and could not be installed automatically.
echo Install it from https://www.python.org/downloads/ ticking "Add python.exe to PATH",
echo or run: winget install --id Python.Python.3.12 -e
pause
exit /b 1

:mounted_check
call :is_mounted
if not errorlevel 1 goto :menu
echo AI partition not mounted yet. Starting Pengwin mount task...
schtasks /run /tn PengwinAI >nul 2>&1
call :wait_mount 30
call :is_mounted
if not errorlevel 1 goto :menu
echo Scheduled task did not mount it. Trying Pengwin directly, silently (may ask for admin)...
if exist "%PENGWIN_EXE%" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%PENGWIN_EXE%' -ArgumentList 'mount','--rw','%PENGWIN_DEV%','%AI_ROOT%' -Verb RunAs -WindowStyle Hidden"
  call :wait_mount 30
)
call :is_mounted
if not errorlevel 1 goto :menu
echo.
echo ERROR: AI partition did not mount at %AI_ROOT%.
echo Check: SSD plugged in, WinFsp installed (winget install --id WinFsp.WinFsp -e),
echo Pengwin staged at %LOCALAPPDATA%\ai-win-runtime\pengwin.exe, device %PENGWIN_DEV% correct.
pause
exit /b 1

:menu
rem ai-win.py shows the firstrun wizard only when this computer has no
rem setup-done marker and no desktop shortcut; otherwise straight to menu.
echo AI partition ready at %AI_ROOT%. Opening menu...
"%PY%" -B "%AI_ROOT%\ai-win.py" %*
set "_rc=%ERRORLEVEL%"
echo.
echo Menu closed. Pengwin runs silently in the background; do not kill pengwin.exe.
pause
exit /b %_rc%

:find_python
set "PY="
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
exit /b 0

:wait_mount
set /a _tries=%~1
:wait_loop
call :is_mounted
if not errorlevel 1 exit /b 0
if %_tries% LEQ 0 exit /b 1
timeout /t 1 /nobreak >nul
set /a _tries-=1
goto :wait_loop

:is_mounted
rem Pengwin/WinFsp quirk: cmd exact-name "if exist" returns false for
rem existing files on the mount; Python lookup works. PY is set before
rem :mounted_check, so use it to test the mount.
"%PY%" -B -c "import os,sys;sys.exit(0 if os.path.isfile(os.path.join(os.environ.get('AI_ROOT',r'C:\mnt\ai'),'ai-win.py')) else 1)" >nul 2>&1
exit /b %ERRORLEVEL%
