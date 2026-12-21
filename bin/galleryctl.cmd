rem Alias of comfyctl. All commands live in one flat namespace.
@echo off
chcp 65001 >nul
for %%V in (HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY PYTHONPATH PYTHONHOME) do set "%%V="
setlocal EnableExtensions DisableDelayedExpansion
if exist "%~dp0..\runtime\python.exe" (
  set "PYEXE=%~dp0..\runtime\python.exe"
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    set "PYEXE=python3"
  ) else (
    set "PYEXE=python"
  )
)
"%PYEXE%" -I -B -X utf8 "%~dp0..\py\main.py" %*
