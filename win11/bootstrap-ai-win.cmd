@echo off
rem ============================================================
rem  AI Bootstrap for a fresh Windows 10/11 machine (standalone)
rem  Copy THIS file alone to the new PC (Desktop/USB), plug in
rem  the AI SSD, double-click. It will:
rem    1. Install WinFsp via winget (if missing)
rem    2. Download pengwin.exe from GitHub althk/pengwin releases
rem       (or reuse a pengwin.exe placed next to this file)
rem    3. Install Python via winget (if missing)
rem    4. Auto-detect the AI partition (largest Linux-type
rem       partition) and mount it read/write at C:\mnt\ai
rem    5. Run firstrun-win.py from the mounted partition
rem  Options:  --check       only report what would happen
rem            --no-firstrun  mount only, do not run firstrun
rem ============================================================
setlocal
title AI Bootstrap
chcp 65001 >nul 2>&1
set PYTHONUTF8=1
if not defined AI_ROOT set "AI_ROOT=C:\mnt\ai"
set "RUNTIME=%LOCALAPPDATA%\ai-win-runtime"
set "PENGWIN_EXE=%RUNTIME%\pengwin.exe"
set "CHECK_ONLY="
set "NO_FIRSTRUN="
set "CONFIRMED="
for %%A in (%*) do (
  if /i "%%A"=="--check" set "CHECK_ONLY=1"
  if /i "%%A"=="--no-firstrun" set "NO_FIRSTRUN=1"
  if /i "%%A"=="--confirmed" set "CONFIRMED=1"
)
if defined CONFIRMED goto :confirmed
echo AI Bootstrap for Windows will:
echo   1. Request administrator rights if needed
echo   2. Install WinFsp via winget if missing
echo   3. Download/reuse pengwin.exe
echo   4. Install Python via winget if missing
echo   5. Detect the AI partition and mount it read/write at C:\mnt\ai
echo      Pengwin runs silently in the background, no window
echo   6. Run firstrun-win.py from the mounted partition
set /p _ans=Continue? [y/n] 
if /i not "%_ans%"=="y" echo Cancelled. Nothing was done. & exit /b 0
:confirmed
if not exist "%RUNTIME%" mkdir "%RUNTIME%" >nul 2>&1

rem --- Admin (WinFsp install + raw disk mount need it) ---
net session >nul 2>&1
if not errorlevel 1 goto :admin_ok
if defined CHECK_ONLY goto :admin_ok
echo Requesting administrator rights...
rem .cmd files have no RunAs verb; elevate cmd.exe running a local copy instead.
if /i not "%~f0"=="%RUNTIME%\bootstrap-ai-win.cmd" copy /y "%~f0" "%RUNTIME%\bootstrap-ai-win.cmd" >nul
set "BOOTSTRAP_SELF=%RUNTIME%\bootstrap-ai-win.cmd"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Start-Process -FilePath 'cmd.exe' -ArgumentList ('/c ' + [char]34 + $env:BOOTSTRAP_SELF + [char]34 + ' %* --confirmed') -Verb RunAs -ErrorAction Stop } catch { Write-Host ('ERROR: administrator elevation failed: ' + $_.Exception.Message); exit 1 }"
if errorlevel 1 (
  echo.
  echo Could not start the elevated window. Right-click this file and choose
  echo "Run as administrator", or accept the UAC prompt and try again.
  pause
  exit /b 1
)
exit /b 0
:admin_ok

rem --- 1. WinFsp ---
sc query WinFsp.Launcher >nul 2>&1
if not errorlevel 1 goto :winfsp_ok
if exist "%ProgramFiles(x86)%\WinFsp" goto :winfsp_ok
if exist "%ProgramFiles%\WinFsp" goto :winfsp_ok
echo [1/5] WinFsp not found. Installing via winget...
if defined CHECK_ONLY echo       (check mode: would run winget install --id WinFsp.WinFsp -e) & goto :winfsp_ok
where winget >nul 2>&1
if errorlevel 1 goto :winfsp_fail
winget install --id WinFsp.WinFsp -e --accept-source-agreements --accept-package-agreements
sc query WinFsp.Launcher >nul 2>&1
if not errorlevel 1 goto :winfsp_ok
if exist "%ProgramFiles(x86)%\WinFsp" goto :winfsp_ok
:winfsp_fail
echo ERROR: WinFsp could not be installed automatically.
echo Install it manually from https://winfsp.dev/ then run this file again.
pause
exit /b 1
:winfsp_ok
echo [1/5] WinFsp OK.

rem --- 2. Pengwin ---
if exist "%PENGWIN_EXE%" goto :pengwin_ok
if exist "%~dp0pengwin.exe" copy /y "%~dp0pengwin.exe" "%PENGWIN_EXE%" >nul & goto :pengwin_ok
if exist "%AI_ROOT%\runtime\pengwin-win\pengwin.exe" copy /y "%AI_ROOT%\runtime\pengwin-win\pengwin.exe" "%PENGWIN_EXE%" >nul & goto :pengwin_ok
echo [2/5] pengwin.exe not found. Downloading from GitHub (althk/pengwin)...
if defined CHECK_ONLY echo       (check mode: would download latest release asset) & goto :pengwin_ok
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $r = Invoke-RestMethod 'https://api.github.com/repos/althk/pengwin/releases/latest'; $a = $r.assets | Where-Object { $_.name -match '^pengwin.*\.exe$' } | Select-Object -First 1; if (-not $a) { exit 2 }; Invoke-WebRequest $a.browser_download_url -OutFile '%PENGWIN_EXE%' } catch { exit 1 }"
if exist "%PENGWIN_EXE%" goto :pengwin_ok
echo ERROR: pengwin.exe download failed.
echo Download it manually from https://github.com/althk/pengwin/releases
echo place pengwin.exe next to this file, then run this file again.
pause
exit /b 1
:pengwin_ok
if not exist "%RUNTIME%\winfsp-x64.dll" if exist "%ProgramFiles(x86)%\WinFsp\bin\winfsp-x64.dll" copy /y "%ProgramFiles(x86)%\WinFsp\bin\winfsp-x64.dll" "%RUNTIME%\winfsp-x64.dll" >nul
if not exist "%RUNTIME%\winfsp-x64.dll" if exist "%ProgramFiles%\WinFsp\bin\winfsp-x64.dll" copy /y "%ProgramFiles%\WinFsp\bin\winfsp-x64.dll" "%RUNTIME%\winfsp-x64.dll" >nul
echo [2/5] Pengwin OK: %PENGWIN_EXE%

rem --- 3. Python ---
call :find_python
if defined PY goto :python_ok
echo [3/5] Python not found. Installing via winget...
if defined CHECK_ONLY echo       (check mode: would run winget install --id Python.Python.3.12 -e) & goto :python_ok
where winget >nul 2>&1
if errorlevel 1 goto :python_fail
winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
call :find_python
if defined PY goto :python_ok
:python_fail
echo ERROR: Python 3.8+ could not be installed automatically.
echo Install it from https://www.python.org/downloads/ ticking "Add python.exe to PATH",
echo then run this file again.
pause
exit /b 1
:python_ok
echo [3/5] Python OK: %PY%

rem --- 4. Detect AI partition + mount ---
call :check_mounted
if defined MOUNTED goto :mounted
echo [4/5] Detecting AI partition (largest Linux-type partition)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Get-Partition | Where-Object { $_.GptType -eq '{0fc63daf-8483-4772-8e79-3d69d8477de4}' } | Sort-Object Size -Descending | Select-Object -First 1; if ($p) { '\\.\Harddisk' + $p.DiskNumber + 'Partition' + $p.PartitionNumber | Out-File -Encoding ascii '%RUNTIME%\pengwin-device.txt'; Write-Host ('       Found: Harddisk' + $p.DiskNumber + 'Partition' + $p.PartitionNumber + ' (' + [math]::Round($p.Size/1GB) + ' GB)') } else { exit 1 }"
if errorlevel 1 goto :no_partition
set /p PENGWIN_DEV=<"%RUNTIME%\pengwin-device.txt"
echo       Mounting %PENGWIN_DEV% at %AI_ROOT% (read/write)...
if defined CHECK_ONLY echo       (check mode: would start pengwin mount --rw) & goto :mounted
for %%D in ("%AI_ROOT%") do if not exist "%%~dpD" mkdir "%%~dpD" >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%PENGWIN_EXE%' -ArgumentList 'mount','--rw','%PENGWIN_DEV%','%AI_ROOT%' -WindowStyle Hidden"
call :wait_mount 30
call :check_mounted
if defined MOUNTED goto :mounted
echo ERROR: AI partition did not mount at %AI_ROOT%.
echo Check the SSD is plugged in. Pengwin runs silently; check Task Manager for pengwin.exe.
pause
exit /b 1
:no_partition
echo ERROR: No Linux-type partition found. Is the AI SSD plugged in?
pause
exit /b 1
:mounted
echo [4/5] AI partition ready at %AI_ROOT%.

rem --- 5. Firstrun ---
if defined CHECK_ONLY echo [5/5] Check mode: would run python %AI_ROOT%\firstrun-win.py & pause & exit /b 0
if defined NO_FIRSTRUN echo [5/5] Mount only. Run firstrun yourself: python %AI_ROOT%\firstrun-win.py & pause & exit /b 0
echo [5/5] Running firstrun...
"%PY%" -B "%AI_ROOT%\firstrun-win.py"
echo.
echo Bootstrap done. Pengwin is running silently in the background; do not kill pengwin.exe while using the AI menu.
pause
exit /b 0

:find_python
set "PY="
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if defined PY exit /b 0
for %%V in (313 312 311 310) do if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
exit /b 0

:wait_mount
set /a _tries=%~1
:wait_loop
call :check_mounted
if defined MOUNTED exit /b 0
if %_tries% LEQ 0 exit /b 1
timeout /t 1 /nobreak >nul
set /a _tries-=1
goto :wait_loop

:check_mounted
set "MOUNTED="
powershell -NoProfile -Command "if (Test-Path '%AI_ROOT%\firstrun-win.py') { exit 0 } else { exit 1 }"
if not errorlevel 1 set "MOUNTED=1"
exit /b 0
