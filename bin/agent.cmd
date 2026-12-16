@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0.." >nul 2>nul || goto unavailable
set "MODE="
if not "%~2"=="" goto usage
if "%~1"=="" goto launch
if "%~1"=="--help" set "MODE=--help"
if "%~1"=="--list" set "MODE=--list"
if "%~1"=="--jsonl" set "MODE=--jsonl"
if not defined MODE goto usage
:launch
set "AGENT_BRIDGE_HOME=%CD%"
set "AGENT_BRIDGE_ROOT=%CD%"
for %%V in (PYTHONHOME PYTHONPATH INTAKE_STATE INTAKE_VAULT INTAKE_REGISTRY INTAKE_SETTINGS EXTRACTOR_HOME PREVIZ_BROWSER) do set "%%V="
set "PYEXE=%CD%\runtime\python.exe"
if not exist "%PYEXE%" for %%I in (python.exe) do set "PYEXE=%%~$PATH:I"
if not defined PYEXE goto missing
if not exist "plugins\agent_gateway\plugin.py" goto missing
"%PYEXE%" -I -B -X utf8 "plugins\agent_gateway\plugin.py" %MODE%
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
:usage
popd
echo {"id":null,"ok":false,"data":null,"error":{"code":"usage_error","message":"Unsupported mode","hint":"--help"}}
exit /b 2
:missing
popd
:unavailable
echo {"id":null,"ok":false,"data":null,"error":{"code":"gateway_unavailable","message":"Gateway not installed","hint":"Check runtime and plugin"}}
exit /b 3
