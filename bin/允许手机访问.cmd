@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title allow phone access to agent-bridge panel
"%SystemRoot%\System32\fltmc.exe" >nul 2>&1
if errorlevel 1 (
  echo Requesting administrator rights...
  set "AB_SELF=%~f0"
  "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "Start-Process -Verb RunAs -FilePath $env:AB_SELF"
  exit /b
)
cd /d "%~dp0.."
echo Adding restricted inbound rule (Private/Domain + LAN sources only)...
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\tools\harden_firewall.ps1" -Apply
if errorlevel 1 (
  echo FAILED. See the messages above, or add the rule manually.
) else (
  echo OK: restricted rule created. Sources are limited to LAN CIDRs.
)
echo.
pause
