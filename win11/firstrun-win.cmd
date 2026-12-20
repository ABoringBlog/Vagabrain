@echo off
rem Fresh Windows 10/11 bootstrap: ensures Python, then runs firstrun-win.py.
rem Copy this file to a local disk (e.g. Desktop) - .cmd files cannot run
rem directly from the Pengwin mount. Prerequisite to read the AI partition:
rem WinFsp (winget install --id WinFsp.WinFsp -e) + Pengwin mount at C:\mnt\ai.
setlocal
chcp 65001 >nul 2>&1
set PYTHONUTF8=1
if not defined AI_ROOT set "AI_ROOT=C:\mnt\ai"
set "PY="
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto :run
echo Python 3 not found. Installing via winget (Python.Python.3.12)...
where winget >nul 2>&1
if errorlevel 1 goto :no_python
winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto :run
:no_python
echo ERROR: install Python 3.8+ from https://www.python.org/downloads/
echo ticking "Add python.exe to PATH", then run this file again.
pause
exit /b 1
:run
if exist "%~dp0firstrun-win.py" (
  "%PY%" -B "%~dp0firstrun-win.py" %*
) else if exist "%~dp0..\firstrun-win.py" (
  "%PY%" -B "%~dp0..\firstrun-win.py" %*
) else if exist "%AI_ROOT%\firstrun-win.py" (
  "%PY%" -B "%AI_ROOT%\firstrun-win.py" %*
) else (
  echo ERROR: firstrun-win.py not found next to this file or at %AI_ROOT%.
  echo Mount the AI partition first: install WinFsp, run Pengwin mount --rw.
  pause
  exit /b 1
)
pause
