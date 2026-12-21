@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
for %%V in (HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY PYTHONPATH PYTHONHOME) do set "%%V="
title agent-bridge panel
cd /d "%~dp0"
set "AGENT_BRIDGE_HOME=%~dp0."
set "AGENT_BRIDGE_ROOT=%~dp0."
for %%V in (INTAKE_STATE INTAKE_VAULT INTAKE_REGISTRY INTAKE_SETTINGS EXTRACTOR_HOME PREVIZ_BROWSER) do set "%%V="
if exist "%~dp0runtime\python.exe" (
  "%~dp0runtime\python.exe" -I -B -X utf8 "%~dp0py\main.py" web --open --tray
  if errorlevel 1 pause
  exit /b
)
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Install Python 3.10+ and add it to PATH.
  pause
  exit /b 1
)
python -I -B -X utf8 "%~dp0py\main.py" web --open --tray
if errorlevel 1 pause
