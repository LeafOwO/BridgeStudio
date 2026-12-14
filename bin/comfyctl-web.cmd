@echo off
rem Start the Web panel and open the tokenized URL (port from config.json).
chcp 65001 >nul
setlocal
where python >nul 2>nul
if %errorlevel%==0 (
  set "PYEXE=python"
) else (
  set "PYEXE=python3"
)
"%PYEXE%" "%~dp0..\py\main.py" web --open %*
