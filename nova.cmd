@echo off
setlocal
rem Run the checkout without changing the caller's working directory.
rem CMD sessions default to auto; explicit --approval-mode still takes precedence.
if not defined NOVA_APPROVAL_MODE set "NOVA_APPROVAL_MODE=auto"
rem All entry points use directories.configure for the shared data layout.
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
if defined NOVA_PYTHON goto configured
if exist "%~dp0.venv\Scripts\python.exe" goto venv
if exist "%~dp0..\.venv\Scripts\python.exe" goto parentvenv
python --version >nul 2>&1
if not errorlevel 1 goto python
py -3 --version >nul 2>&1
if not errorlevel 1 goto py
>&2 echo NOVA requires Python 3.12+. Install it or set NOVA_PYTHON to python.exe.
exit /b 1
:configured
"%NOVA_PYTHON%" -X utf8 -m nova.console %*
exit /b %errorlevel%
:venv
"%~dp0.venv\Scripts\python.exe" -X utf8 -m nova.console %*
exit /b %errorlevel%
:parentvenv
"%~dp0..\.venv\Scripts\python.exe" -X utf8 -m nova.console %*
exit /b %errorlevel%
:python
python -X utf8 -m nova.console %*
exit /b %errorlevel%
:py
py -3 -X utf8 -m nova.console %*
exit /b %errorlevel%
