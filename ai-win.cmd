@echo off
rem Portable AI menu (any USB/drive/folder). No mount needed.
setlocal
title AI Menu
chcp 65001 >nul 2>&1
set PYTHONUTF8=1
cd /d "%~dp0"
set "PY="
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
for %%V in (314 313 312 311 310) do if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
for %%V in (314 313 312 311 310) do if not defined PY if exist "%ProgramFiles%\Python%%V\python.exe" set "PY=%ProgramFiles%\Python%%V\python.exe"
if not defined PY (echo Python 3 not found. Install Python 3.8+ with Add to PATH, then retry. & pause & exit /b 1)
"%PY%" -B "%~dp0ai-win.py" %*
