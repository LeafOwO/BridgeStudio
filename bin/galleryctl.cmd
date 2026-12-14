@echo off
rem Alias of comfyctl. All commands live in one flat namespace.
chcp 65001 >nul
setlocal
where python >nul 2>nul
if %errorlevel%==0 (
  set "PYEXE=python"
) else (
  set "PYEXE=python3"
)
"%PYEXE%" "%~dp0..\py\main.py" %*
