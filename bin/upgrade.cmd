@echo off
rem Painless upgrade: overlay the new release onto the install dir,
rem keeping config.json / workflows / pools / .state.
rem Usage:
rem   bin\upgrade.cmd                       upgrade current dir
rem   bin\upgrade.cmd --from-zip new.zip --target TARGET_DIR
chcp 65001 >nul
setlocal
where python >nul 2>nul
if %errorlevel%==0 (
  set "PYEXE=python"
) else (
  set "PYEXE=python3"
)
"%PYEXE%" "%~dp0..\tools\upgrade.py" %*
